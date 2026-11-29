"""
Public sign-up.

  GET/POST /register    Create an EMPLOYEE account that waits for a manager's approval

How it fits the rest of the app:
  1. Someone signs up here. The account is always an employee (any "role"
     sent with the form is ignored) and starts with pending_approval = True.
  2. Until a manager approves it, the account can't log in (auth.login) and
     any session is refused (auth.load_logged_in_user).
  3. A manager sees it under "Waiting for approval" on the Employees page and
     approves or rejects it (employees.approve_signup / reject_signup).
"""

from flask import Blueprint, flash, g, redirect, render_template, request, url_for
from sqlalchemy.exc import IntegrityError

from auth import home_for, password_problem
from employees import read_account_form
from models import ROLE_EMPLOYEE, User, db, log_activity

registration_bp = Blueprint("registration", __name__)


@registration_bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user is not None:
        return redirect(home_for(g.user))

    if request.method == "GET":
        return render_template("register.html", values={}, errors={})

    values, errors = read_account_form(request.form)
    password = request.form.get("password", "")
    confirm = request.form.get("confirm_password", "")
    problem = password_problem(password, values["username"])
    if problem:
        errors["password"] = problem
    elif password != confirm:
        errors["confirm_password"] = "The passwords don't match."
    if errors:
        return render_template("register.html", values=values, errors=errors), 400

    user = User(
        username=values["username"],
        email=values["email"],
        full_name=values["full_name"],
        role=ROLE_EMPLOYEE,       # always an employee; managers only via `flask create-manager`
        pending_approval=True,    # can't log in until a manager approves
    )
    user.set_password(password)  # only the hash is stored
    try:
        db.session.add(user)
        db.session.flush()  # UNIQUE username/email checked here
        log_activity(
            user.id, f"Signed up as '{user.username}' (waiting for manager approval)",
            category="account", target_user_id=user.id,
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        errors["username"] = "That username or email was just taken. Choose another."
        return render_template("register.html", values=values, errors=errors), 400

    flash("Account created. A manager must approve it before you can log in.", "success")
    return redirect(url_for("auth.login"))
