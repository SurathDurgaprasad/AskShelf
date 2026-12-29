import io

from PIL import Image, ImageOps

from .. import Problem, ocr
from . import reader

NEEDS_TESSERACT = "Reading pictures needs Tesseract. Install it and add this file again."


def picture_text(im):
    if im.width * im.height > 25_000_000:
        raise Problem("Image too large. Keep images below 25 megapixels.")
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((3000, 3000))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return ocr.image_text(buf.getvalue())


@reader("png", "jpg", "jpeg", "bmp", "tif", "tiff", "webp")
def read_image(data, notes):
    if not ocr.available():
        raise Problem(NEEDS_TESSERACT)
    with Image.open(io.BytesIO(data)) as im:
        yield "Image · OCR", picture_text(im)
