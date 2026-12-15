"""The client's WordPress media library, reached through the Query Rocket Connector plugin (1.6.0+).

Images live in WordPress, on the client's own domain. Query Rocket only browses, uploads and describes them.
Uploads are opened and re-saved here first (right way up, web-sized, camera data such as GPS removed), so
WordPress receives a clean, reasonably small file."""
import base64
import io

from PIL import Image, ImageOps, UnidentifiedImageError

from . import connector

MIN_PLUGIN = "1.6.0"
MAX_UPLOAD = 20 * 1024 * 1024
MAX_SIDE = 2400
Image.MAX_IMAGE_PIXELS = 60_000_000


class Refused(Exception):
    pass


def ready(site):
    return bool(getattr(site, "connector", None)) and connector._plugin_at_least(site, MIN_PLUGIN)


def clean(data, filename):
    """bytes → (bytes, filename) ready for WordPress. Raises Refused."""
    if not data:
        raise Refused("That file is empty.")
    if len(data) > MAX_UPLOAD:
        raise Refused("Images can be up to 20 MB.")
    try:
        Image.open(io.BytesIO(data)).verify()
        img = Image.open(io.BytesIO(data))
        fmt = img.format
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError):
        raise Refused("That isn't an image we can use. Upload a JPG, PNG, WebP or GIF.")
    if fmt not in ("JPEG", "PNG", "WEBP", "GIF"):
        raise Refused("Upload a JPG, PNG, WebP or GIF.")
    stem = (filename or "image").rsplit("/", 1)[-1].rsplit(".", 1)[0][:80] or "image"
    if fmt == "GIF" and getattr(img, "is_animated", False):
        if len(data) > 8 * 1024 * 1024:
            raise Refused("That GIF is too big. Keep animations under 8 MB.")
        return data, f"{stem}.gif"   # animations are left as they are
    img = ImageOps.exif_transpose(img)
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    out = io.BytesIO()
    if fmt == "JPEG" or (fmt != "PNG" and img.mode not in ("RGBA", "LA", "P")):
        img.convert("RGB").save(out, "JPEG", quality=85, optimize=True, progressive=True)
        ext = "jpg"
    elif fmt == "WEBP":
        img.save(out, "WEBP", quality=85)
        ext = "webp"
    else:
        img.save(out, "PNG", optimize=True)
        ext = "png"
    body = out.getvalue()
    if len(body) > 5 * 1024 * 1024:  # a huge PNG: send it as a JPEG instead
        out = io.BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=82, optimize=True, progressive=True)
        body, ext = out.getvalue(), "jpg"
    return body, f"{stem}.{ext}"


def library(site, search="", page=1):
    return connector.call(site, "POST", "/media", {"search": search[:100], "page": page, "per_page": 40}, timeout=30)


def upload(site, data, filename, alt=""):
    body, name = clean(data, filename)
    return connector.call(site, "POST", "/media-upload", {
        "filename": name, "data": base64.b64encode(body).decode(), "alt": alt[:300]}, timeout=90)


def set_alt(site, attachment_id, alt):
    return connector.call(site, "POST", "/media-alt", {"id": int(attachment_id), "alt": alt[:300]}, timeout=30)
