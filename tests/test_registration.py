"""Public sign-up with manager approval, login lockout, and security headers."""

from datetime import timedelta

import pytest

from conftest import PASSWORD, login
from models import ActivityLog, User, db, utc_now

NEW_PASSWORD = "Warehouse2026"


def sign_up(client, **changes):
    data = {
        "full_name": "Casey Park", "username": "casey", "email": "casey@example.com",
        "password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD, **changes,
    }
    return client.post("/register", data=data)


def get_user(app, username):
    with app.app_context():
        return User.query.filter_by(username=username).first()


def logout(client):
    client.post("/logout")


# ---------------------------------------------------------------------------
# Signing up
# ---------------------------------------------------------------------------

def test_sign_up_page_is_public(client):
    page = client.get("/register")
    assert page.status_code == 200
    assert "Create an account" in page.get_data(as_text=True)


def test_sign_up_creates_pending_employee(app, client):
    response = sign_up(client)
    assert response.status_code == 302 and response.headers["Location"].endswith("/login")

    user = get_user(app, "casey")
    assert user.role == "employee"
    assert user.pending_approval and user.is_active and not user.is_deleted
    assert user.password_hash != NEW_PASSWORD  # stored hashed
    with app.app_context():
        assert ActivityLog.query.filter_by(target_user_id=user.id, category="account").count() == 1


def test_role_in_form_is_ignored(app, client):
    sign_up(client, role="manager")
    assert get_user(app, "casey").role == "employee"


@pytest.mark.parametrize("changes, field_error", [
    ({"username": "a"}, "Username must be 3-30 characters"),
    ({"username": "alice"}, "already taken"),
    ({"email": "not-an-email"}, "valid email"),
    ({"full_name": ""}, "Full name is required"),
    ({"password": "short1", "confirm_password": "short1"}, "at least 10 characters"),
    ({"password": "onlyletters", "confirm_password": "onlyletters"}, "one letter and one number"),
    ({"confirm_password": "Different2026"}, "don&#39;t match"),
])
def test_invalid_sign_up_is_rejected(app, client, changes, field_error):
    response = sign_up(client, **changes)
    assert response.status_code == 400
    assert field_error in response.get_data(as_text=True)
    with app.app_context():
        assert User.query.filter_by(email="casey@example.com").first() is None


def test_logged_in_user_is_sent_home_from_sign_up(client):
    login(client, "alice")
    assert client.get("/register").status_code == 302


# ---------------------------------------------------------------------------
# Approval workflow: sign up -> manager approves/rejects -> log in
# ---------------------------------------------------------------------------

def test_pending_account_cannot_log_in(app, client):
    sign_up(client)
    response = login(client, "casey", NEW_PASSWORD)
    assert response.status_code == 403
    assert "waiting for a manager" in response.get_data(as_text=True)
    assert client.get("/inventory").status_code == 302  # still logged out


def test_manager_sees_and_approves_sign_up(app, client):
    sign_up(client)
    casey = get_user(app, "casey")

    login(client, "boss")
    page = client.get("/employees").get_data(as_text=True)
    assert "Waiting for approval" in page and "casey@example.com" in page
    client.post(f"/employees/{casey.id}/approve")
    assert not get_user(app, "casey").pending_approval
    assert "Waiting for approval" not in client.get("/employees").get_data(as_text=True)
    logout(client)

    response = login(client, "casey", NEW_PASSWORD)
    assert response.status_code == 302 and response.headers["Location"].endswith("/employee")


def test_manager_rejects_sign_up(app, client):
    sign_up(client)
    casey = get_user(app, "casey")
    login(client, "boss")
    client.post(f"/employees/{casey.id}/reject")
    casey = get_user(app, "casey")
    assert casey.is_deleted and not casey.pending_approval
    assert casey.deletion_reason == "Sign-up rejected"
    logout(client)

    assert login(client, "casey", NEW_PASSWORD).status_code == 403
    # Approving afterwards does nothing.
    login(client, "boss")
    client.post(f"/employees/{casey.id}/approve")
    assert get_user(app, "casey").is_deleted


def test_employee_cannot_approve_sign_ups(app, client):
    sign_up(client)
    casey = get_user(app, "casey")
    login(client, "alice")
    assert client.post(f"/employees/{casey.id}/approve").status_code == 403
    assert client.post(f"/employees/{casey.id}/reject").status_code == 403
    assert get_user(app, "casey").pending_approval


def test_logged_out_visitor_cannot_approve(app, client):
    sign_up(client)
    casey = get_user(app, "casey")
    response = client.post(f"/employees/{casey.id}/approve")
    assert response.status_code == 302 and "/login" in response.headers["Location"]
    assert get_user(app, "casey").pending_approval


# ---------------------------------------------------------------------------
# Login lockout (brute-force protection)
# ---------------------------------------------------------------------------

def test_five_wrong_passwords_lock_the_account(app, client):
    for _ in range(5):
        assert login(client, "alice", "wrong-password").status_code == 401
    response = login(client, "alice")  # even the RIGHT password is refused now
    assert response.status_code == 429
    assert "Too many failed attempts" in response.get_data(as_text=True)
    with app.app_context():
        assert ActivityLog.query.filter(ActivityLog.action.like("Login locked for 'alice'%")).count() == 1


def test_lock_expires(app, client):
    for _ in range(5):
        login(client, "alice", "wrong-password")
    with app.app_context():
        alice = User.query.filter_by(username="alice").one()
        alice.locked_until = utc_now() - timedelta(seconds=1)
        db.session.commit()
    assert login(client, "alice").status_code == 302


def test_successful_login_resets_the_count(app, client):
    for _ in range(4):
        login(client, "alice", "wrong-password")
    assert login(client, "alice").status_code == 302
    logout(client)
    for _ in range(4):
        login(client, "alice", "wrong-password")
    assert login(client, "alice", PASSWORD).status_code == 302  # not locked: count restarted


def test_unknown_username_gets_the_normal_error(client):
    for _ in range(6):
        response = login(client, "nobody_here", "wrong-password")
    assert response.status_code == 401
    assert "Invalid username or password" in response.get_data(as_text=True)


# ---------------------------------------------------------------------------
# Security headers
# ---------------------------------------------------------------------------

def test_security_headers_on_every_page(client):
    for url in ["/login", "/register"]:
        headers = client.get(url).headers
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "same-origin"
