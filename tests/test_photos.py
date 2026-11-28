"""Product photos: uploading, viewing, removing, limits, and who may do what."""

from io import BytesIO

from PIL import Image

from conftest import login, product_id
from models import ActivityLog, Product, ProductPhoto, db
from photos import MAX_PHOTOS_PER_PRODUCT, MAX_SIDE


def image_bytes(fmt="PNG", size=(40, 30), color=(200, 30, 30), mode="RGB", exif=None):
    buffer = BytesIO()
    image = Image.new(mode, size, color)
    if exif is not None:
        image.save(buffer, fmt, exif=exif)
    else:
        image.save(buffer, fmt)
    return buffer.getvalue()


def upload(client, pid, *files):
    """files: (bytes, filename) pairs."""
    data = {"photos": [(BytesIO(content), name) for content, name in files]}
    return client.post(f"/products/{pid}/photos", data=data, content_type="multipart/form-data")


def photos_of(app, pid):
    with app.app_context():
        return ProductPhoto.query.filter_by(product_id=pid).order_by(ProductPhoto.id).all()


def test_employee_uploads_photos_and_they_show_on_product_page(app, client):
    pid = product_id(app, "T-1")
    login(client, "alice")
    response = upload(client, pid, (image_bytes("PNG"), "a.png"), (image_bytes("JPEG"), "b.jpg"))
    assert response.status_code == 302 and response.headers["Location"].endswith("#photos")

    photos = photos_of(app, pid)
    assert len(photos) == 2
    page = client.get(f"/products/{pid}").get_data(as_text=True)
    for photo in photos:
        assert f"/products/{pid}/photos/{photo.id}" in page

    with app.app_context():
        log = ActivityLog.query.filter_by(product_id=pid).order_by(ActivityLog.id.desc()).first()
        assert log.action == "Added 2 photos to T-1"


def test_photo_is_served_as_resized_jpeg_without_exif(app, client):
    pid = product_id(app, "T-1")
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"  # any EXIF tag; GPS data would be removed the same way
    login(client, "boss")
    upload(client, pid, (image_bytes("JPEG", size=(4000, 2000), exif=exif.tobytes()), "big.jpg"))

    photo = photos_of(app, pid)[0]
    response = client.get(f"/products/{pid}/photos/{photo.id}")
    assert response.status_code == 200
    assert response.mimetype == "image/jpeg"
    assert "private" in response.headers["Cache-Control"]
    served = Image.open(BytesIO(response.data))
    assert served.format == "JPEG"
    assert served.size == (MAX_SIDE, MAX_SIDE // 2)
    assert not served.getexif()


def test_transparent_png_is_accepted(app, client):
    pid = product_id(app, "T-1")
    login(client, "alice")
    upload(client, pid, (image_bytes("PNG", mode="RGBA", color=(0, 0, 0, 0)), "clear.png"))
    assert len(photos_of(app, pid)) == 1


def test_non_image_is_rejected_and_nothing_saved(app, client):
    pid = product_id(app, "T-1")
    login(client, "alice")
    response = upload(
        client, pid, (image_bytes("PNG"), "good.png"), (b"<script>alert(1)</script>", "evil.png")
    )
    assert response.status_code == 302
    assert photos_of(app, pid) == []  # the good file isn't saved either
    page = client.get(f"/products/{pid}").get_data(as_text=True)
    assert "evil.png couldn&#39;t be read as an image" in page


def test_upload_with_no_file(app, client):
    pid = product_id(app, "T-1")
    login(client, "alice")
    client.post(f"/products/{pid}/photos", data={}, content_type="multipart/form-data")
    assert photos_of(app, pid) == []


def test_photo_limit_per_product(app, client):
    pid = product_id(app, "T-1")
    login(client, "alice")
    files = [(image_bytes(), f"{n}.png") for n in range(MAX_PHOTOS_PER_PRODUCT)]
    upload(client, pid, *files)
    assert len(photos_of(app, pid)) == MAX_PHOTOS_PER_PRODUCT

    upload(client, pid, (image_bytes(), "one-too-many.png"))
    assert len(photos_of(app, pid)) == MAX_PHOTOS_PER_PRODUCT
    page = client.get(f"/products/{pid}").get_data(as_text=True)
    assert 'id="photos-input"' not in page  # upload form hidden when full


def test_request_over_size_limit_is_refused(app, client):
    app.config["MAX_CONTENT_LENGTH"] = 1000
    pid = product_id(app, "T-1")
    login(client, "alice")
    response = upload(client, pid, (b"x" * 5000, "huge.png"))
    assert response.status_code == 413
    assert photos_of(app, pid) == []


def test_photos_require_login(app, client):
    pid = product_id(app, "T-1")
    login(client, "alice")
    upload(client, pid, (image_bytes(), "a.png"))
    photo = photos_of(app, pid)[0]
    client.post("/logout")

    assert client.get(f"/products/{pid}/photos/{photo.id}").status_code == 302
    upload(client, pid, (image_bytes(), "b.png"))
    assert len(photos_of(app, pid)) == 1


def test_photo_must_belong_to_product_in_url(app, client):
    pid, other = product_id(app, "T-1"), product_id(app, "T-2")
    login(client, "alice")
    upload(client, pid, (image_bytes(), "a.png"))
    photo = photos_of(app, pid)[0]
    assert client.get(f"/products/{other}/photos/{photo.id}").status_code == 404
    assert client.post(f"/products/{other}/photos/{photo.id}/delete").status_code == 404


def test_uploader_can_remove_own_photo(app, client):
    pid = product_id(app, "T-1")
    login(client, "alice")
    upload(client, pid, (image_bytes(), "a.png"))
    photo = photos_of(app, pid)[0]
    assert client.post(f"/products/{pid}/photos/{photo.id}/delete").status_code == 302
    assert photos_of(app, pid) == []


def test_other_employee_cannot_remove_photo_but_manager_can(app, client):
    pid = product_id(app, "T-1")
    login(client, "alice")
    upload(client, pid, (image_bytes(), "a.png"))
    photo = photos_of(app, pid)[0]

    client.post("/logout")
    login(client, "bob")
    assert client.post(f"/products/{pid}/photos/{photo.id}/delete").status_code == 403
    assert len(photos_of(app, pid)) == 1

    client.post("/logout")
    login(client, "boss")
    client.post(f"/products/{pid}/photos/{photo.id}/delete")
    assert photos_of(app, pid) == []
    with app.app_context():
        assert ActivityLog.query.filter_by(action="Removed a photo from T-1").count() == 1


def test_archived_product_photos_are_read_only(app, client):
    pid = product_id(app, "T-1")
    login(client, "boss")
    upload(client, pid, (image_bytes(), "a.png"))
    photo = photos_of(app, pid)[0]
    with app.app_context():
        product = db.session.get(Product, pid)
        product.is_archived = True
        db.session.commit()

    upload(client, pid, (image_bytes(), "b.png"))
    client.post(f"/products/{pid}/photos/{photo.id}/delete")
    assert len(photos_of(app, pid)) == 1
    assert client.get(f"/products/{pid}/photos/{photo.id}").status_code == 200  # still viewable
