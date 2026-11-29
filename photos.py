"""
Product photos.

  POST /products/<id>/photos                       Upload photos      (anyone who can edit the product)
  GET  /products/<id>/photos/<photo_id>            Show one photo     (everyone logged in)
  POST /products/<id>/photos/<photo_id>/delete     Remove a photo     (managers, or whoever uploaded it)

Photos are stored in the database (table product_photos), not on disk:
Cloud Run's disk is wiped every time the app restarts.

Every upload is opened with Pillow and saved again as a new JPEG. That:
  * rejects anything that isn't really an image (whatever its file name says),
  * shrinks phone photos (often 3-8 MB) to a few hundred KB,
  * removes EXIF data, which can include the GPS location a photo was taken at.
"""

from io import BytesIO

from flask import Blueprint, Response, abort, flash, g, redirect, request, url_for
from PIL import Image, ImageOps, UnidentifiedImageError

from auth import login_required
from models import Product, ProductPhoto, db, log_activity

photos_bp = Blueprint("photos", __name__, url_prefix="/products")

MAX_PHOTOS_PER_PRODUCT = 8
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # per file, before resizing
MAX_SIDE = 1600                      # longest side after resizing, in pixels
MAX_PIXELS = 50_000_000              # refuse giant images (50 megapixels) before decoding them
JPEG_QUALITY = 85
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "GIF"}
# What the file picker offers. iPhones convert HEIC photos to JPEG for these.
ACCEPT_TYPES = "image/jpeg,image/png,image/webp,image/gif"


class PhotoError(ValueError):
    """An upload that can't be used. The message is shown to the user."""


def process_photo(raw_bytes, filename):
    """Check one uploaded image and return (jpeg_bytes, width, height)."""
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise PhotoError(f"{filename} is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    try:
        with Image.open(BytesIO(raw_bytes)) as image:
            # Image.open only reads the header, so these checks are cheap.
            if image.format not in ALLOWED_FORMATS:
                raise PhotoError(f"{filename} isn't a JPEG, PNG, WebP or GIF image.")
            if image.width * image.height > MAX_PIXELS:
                raise PhotoError(f"{filename} is too large (over 50 megapixels).")

            image = ImageOps.exif_transpose(image)  # phone photos: turn the right way up
            image.thumbnail((MAX_SIDE, MAX_SIDE))   # keeps the shape; never enlarges

            # JPEG has no transparency: put transparent images on white.
            if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                image = image.convert("RGBA")
                background = Image.new("RGB", image.size, "white")
                background.paste(image, mask=image.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")

            output = BytesIO()
            # No exif= argument, so the new file carries no EXIF/GPS data.
            image.save(output, "JPEG", quality=JPEG_QUALITY, optimize=True)
            return output.getvalue(), image.width, image.height
    except PhotoError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise PhotoError(f"{filename} couldn't be read as an image.") from None


def photos_url(product):
    return url_for("products.detail", product_id=product.id) + "#photos"


def can_delete_photo(user, photo):
    return user.is_manager or photo.uploaded_by_id == user.id


def get_photo_or_404(product_id, photo_id):
    photo = db.session.get(ProductPhoto, photo_id)
    if photo is None or photo.product_id != product_id:
        abort(404)
    return photo


@photos_bp.route("/<int:product_id>/photos", methods=["POST"])
@login_required  # same rule as editing product details
def upload(product_id):
    # Lock the product row so two uploads at once can't go over the limit.
    product = db.session.execute(
        db.select(Product).where(Product.id == product_id).with_for_update()
    ).scalar_one_or_none()
    if product is None:
        abort(404)
    if product.is_archived:
        flash("Archived products can't get new photos.", "error")
        return redirect(photos_url(product))

    files = [f for f in request.files.getlist("photos") if f and f.filename]
    if not files:
        flash("Choose at least one photo to upload.", "error")
        return redirect(photos_url(product))

    room = MAX_PHOTOS_PER_PRODUCT - len(product.photos)
    if len(files) > room:
        if room <= 0:
            flash(f"This product already has {MAX_PHOTOS_PER_PRODUCT} photos. Remove one first.", "error")
        else:
            flash(f"You can add {room} more photo{'s' if room != 1 else ''} to this product.", "error")
        return redirect(photos_url(product))

    # Check every file first, so a bad file doesn't leave half the upload saved.
    processed = []
    for file in files:
        try:
            processed.append(process_photo(file.read(MAX_UPLOAD_BYTES + 1), file.filename))
        except PhotoError as error:
            flash(f"No photos were added: {error}", "error")
            return redirect(photos_url(product))

    for data, width, height in processed:
        db.session.add(ProductPhoto(
            product_id=product.id, data=data, content_type="image/jpeg",
            width=width, height=height, size_bytes=len(data), uploaded_by_id=g.user.id,
        ))
    count = len(processed)
    log_activity(
        g.user.id, f"Added {count} photo{'s' if count != 1 else ''} to {product.sku}",
        product.id, category="product_edited",
    )
    db.session.commit()
    flash(f"{count} photo{'s' if count != 1 else ''} added.", "success")
    return redirect(photos_url(product))


@photos_bp.route("/<int:product_id>/photos/<int:photo_id>")
@login_required
def show(product_id, photo_id):
    photo = get_photo_or_404(product_id, photo_id)
    response = Response(photo.data, mimetype=photo.content_type)
    # A photo never changes after upload (a new upload gets a new id), so the
    # browser may keep it -- "private" so shared caches never store it.
    response.headers["Cache-Control"] = "private, max-age=86400"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@photos_bp.route("/<int:product_id>/photos/<int:photo_id>/delete", methods=["POST"])
@login_required
def delete(product_id, photo_id):
    photo = get_photo_or_404(product_id, photo_id)
    product = photo.product
    if not can_delete_photo(g.user, photo):
        abort(403)
    if product.is_archived:
        flash("Photos of archived products can't be changed.", "error")
        return redirect(photos_url(product))

    db.session.delete(photo)
    log_activity(g.user.id, f"Removed a photo from {product.sku}", product.id, category="product_edited")
    db.session.commit()
    flash("Photo removed.", "success")
    return redirect(photos_url(product))
