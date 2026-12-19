"""Print document resizing. Preserve PDF resources and TIFF ink channels."""
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import cv2
import fitz
import numpy as np
import tifffile
from PIL import Image

DOCUMENT_EXTENSIONS = {".pdf", ".tif", ".tiff"}
# MuPDF cannot safely process multiple documents concurrently in worker threads.
_document_lock = Lock()


def fit_pixels(size, width_cm, height_cm):
    factors = [
        max(1, round(cm * 300 / 2.54)) / length
        for length, cm in zip(size, (width_cm, height_cm)) if cm and cm > 0
    ]
    if not factors:
        raise ValueError("Не указана ни ширина, ни высота")
    scale = min(factors)
    return tuple(max(1, round(length * scale)) for length in size)


def _print_alpha(source, filtered):
    """Keep original interior opacity, with a hard 50% coverage cut at print edges."""
    maximum = np.iinfo(source.dtype).max
    if source.min() > 0:
        return filtered
    solid = filtered > maximum // 2
    result = solid.astype(source.dtype) * maximum
    partial = (source > 0) & (source < maximum)
    if partial.any():
        # Avoid propagating ringing from the resize filter into opaque regions.
        interior = cv2.erode(source, None) > 0
        original = cv2.resize(
            np.where(partial & interior, source, 0).astype(source.dtype),
            (filtered.shape[1], filtered.shape[0]), interpolation=cv2.INTER_NEAREST_EXACT,
        )
        # A retained translucent patch may meet the cut after downsampling.
        # Its outermost pixels must also be solid, including diagonal neighbours.
        interior_opacity = original > 0
        result[interior_opacity] = original[interior_opacity]
        result[interior_opacity & (cv2.erode(result, None) == 0)] = maximum
    if not result.any() and source.any():
        raise ValueError("После обработки контура рисунок исчезает. Проверьте размер и непрозрачность принта.")
    return result


def resize_rgba(image, size):
    # Pillow filters RGB in premultiplied space. Change coverage only after
    # unpremultiplication so the ink colour at the new contour stays intact.
    result = image.resize(size, Image.Resampling.LANCZOS)
    source = np.asarray(image.getchannel("A"))
    if source.min() == 0:
        alpha = _print_alpha(source, np.asarray(result.getchannel("A")))
        result.putalpha(Image.fromarray(alpha))
    return result


def _resize_pdf_raster(page, size):
    """Resample a single full-page RGB image and its soft mask in their native space."""
    images = page.get_images()
    if len(images) != 1 or page.rotation:
        return
    xref, mask, width, height, bits, space, _, _, codec = images[0][:9]
    if not mask or bits != 8 or codec != "FlateDecode" or space not in ("DeviceRGB", "ICCBased"):
        return
    doc = page.parent
    placements = page.get_image_info()
    if len(placements) != 1 or placements[0]["colorspace"] != 3:
        return
    if placements[0]["transform"][1] or placements[0]["transform"][2] or not all(
        abs(a - b) < 0.01 for a, b in zip(placements[0]["bbox"], page.rect)
    ):
        return
    if any(doc.xref_get_key(ref, key)[0] != "null" for ref in (xref, mask) for key in ("Decode", "Matte")):
        return
    if any(doc.xref_get_key(mask, key)[1] != str(value) for key, value in (
        ("BitsPerComponent", 8), ("Width", width), ("Height", height), ("ColorSpace", "/DeviceGray")
    )):
        return
    rgb, alpha = doc.xref_stream(xref), doc.xref_stream(mask)
    if len(rgb) != width * height * 3 or len(alpha) != width * height:
        return
    image = Image.frombytes("RGB", (width, height), rgb)
    image.putalpha(Image.frombytes("L", (width, height), alpha))
    result = resize_rgba(image, size)
    for ref, channel in ((xref, result.convert("RGB")), (mask, result.getchannel("A"))):
        doc.xref_set_key(ref, "Interpolate", "false")
        doc.xref_set_key(ref, "Width", str(size[0]))
        doc.xref_set_key(ref, "Height", str(size[1]))
        doc.xref_set_key(ref, "DecodeParms", "null")
        doc.update_stream(ref, channel.tobytes(), compress=True)


def _print_pdf_masks(page, processed):
    """Also handle masks on rotated, shared and multi-image PDF pages."""
    doc = page.parent
    for image in page.get_images():
        mask = image[1]
        if not mask or mask in processed:
            continue
        processed.add(mask)
        if doc.xref_get_key(mask, "ColorSpace")[1] != "/DeviceGray":
            continue
        if doc.xref_get_key(mask, "BitsPerComponent")[1] != "8":
            continue
        if any(doc.xref_get_key(mask, key)[0] != "null" for key in ("Decode", "Matte")):
            continue
        width, height = (int(doc.xref_get_key(mask, key)[1]) for key in ("Width", "Height"))
        pixels = np.frombuffer(doc.xref_stream(mask), dtype=np.uint8)
        if pixels.size != width * height:
            continue
        alpha = pixels.reshape(height, width)
        doc.xref_set_key(mask, "Interpolate", "false")
        if alpha.min() == 0 and np.any((alpha > 0) & (alpha < 255)):
            doc.xref_set_key(mask, "DecodeParms", "null")
            doc.update_stream(mask, _print_alpha(alpha, alpha).tobytes(), compress=True)


def _resize_pdf(source, output, width, height):
    with fitz.open(source) as original, fitz.open() as result:
        if not original.is_pdf or original.needs_pass or not original.page_count:
            raise ValueError("Проверьте PDF и защиту паролем")
        processed = set()
        for page in original:
            size = fit_pixels((page.rect.width, page.rect.height), width, height)
            # Shared resources on different pages can have different print sizes.
            if original.page_count == 1:
                _resize_pdf_raster(page, size)
            _print_pdf_masks(page, processed)
            target = result.new_page(width=size[0] * 72 / 300, height=size[1] * 72 / 300)
            if page.first_annot or page.first_widget:
                raise ValueError("Перед печатью объедините аннотации и поля PDF со страницей")
            if page.get_contents():
                target.show_pdf_page(target.rect, original, page.number)
        result.save(output, garbage=3, deflate=True)


def _resize_channels(data, size, extras):
    maximum = np.iinfo(data.dtype).max
    result = np.empty((size[1], size[0], data.shape[2]), dtype=data.dtype)
    interpolation = cv2.INTER_AREA if size[0] < data.shape[1] else cv2.INTER_LANCZOS4
    # Filter unassociated alpha in premultiplied space to avoid fringes.
    alpha = None
    associated = bool(extras and extras[0] == tifffile.EXTRASAMPLE.ASSOCALPHA)
    if associated or (extras and extras[0] == tifffile.EXTRASAMPLE.UNASSALPHA):
        alpha = data[:, :, -1].astype(np.float32) / maximum
        resized_alpha = cv2.resize(alpha, size, interpolation=interpolation)
        filtered_alpha = np.rint(resized_alpha.clip(0, 1) * maximum).astype(data.dtype)
        result[:, :, -1] = _print_alpha(data[:, :, -1], filtered_alpha)
    for index in range(data.shape[2] - int(alpha is not None)):
        channel = data[:, :, index]
        if alpha is None:
            result[:, :, index] = cv2.resize(channel, size, interpolation=interpolation)
        else:
            premultiplied = channel.astype(np.float32) if associated else channel * alpha
            filtered = cv2.resize(premultiplied, size, interpolation=interpolation)
            np.divide(filtered, resized_alpha, out=filtered, where=resized_alpha > 0)
            filtered[resized_alpha <= 0] = 0
            if associated:
                filtered.clip(0, maximum, out=filtered)
                filtered *= result[:, :, -1].astype(np.float32) / maximum
            result[:, :, index] = np.rint(filtered.clip(0, maximum))
    return result


def _resize_tiff(source, output, width, height):
    with tifffile.TiffFile(source) as original, tifffile.TiffWriter(output) as result:
        if not len(original.pages):
            raise ValueError("В TIFF нет страниц")
        for page in original.pages:
            if page.photometric not in (0, 1, 2, 3, 5) or page.dtype not in (np.bool_, np.uint8, np.uint16):
                raise ValueError("Требуется TIFF в градациях серого, RGB или CMYK, 8 или 16 бит")
            if len(page.extrasamples) > 1:
                raise ValueError("В TIFF несколько дополнительных каналов")
            data = page.asarray(maxworkers=1)
            photometric = page.photometric
            if photometric == tifffile.PHOTOMETRIC.PALETTE:
                data = page.colormap.T[data]
                photometric = tifffile.PHOTOMETRIC.RGB
            elif data.dtype == np.bool_:
                data = data.astype(np.uint8) * 255
            if page.planarconfig == 2:
                data = np.moveaxis(data, 0, -1)
            if data.ndim == 2:
                data = data[:, :, None]
            orientation = page.tags.valueof(274, default=1)
            if orientation in (5, 6, 7, 8):
                data = data.transpose(1, 0, 2)
            if orientation in (2, 3, 6, 7):
                data = data[:, ::-1]
            if orientation in (3, 4, 7, 8):
                data = data[::-1]
            size = fit_pixels((data.shape[1], data.shape[0]), width, height)
            scaled = _resize_channels(data, size, page.extrasamples)
            if scaled.shape[2] == 1:
                scaled = scaled[:, :, 0]
            result.write(
                scaled, photometric=photometric, extrasamples=page.extrasamples or None,
                planarconfig="contig" if scaled.ndim == 3 else None,
                resolution=(300, 300), resolutionunit="INCH", compression="deflate",
                iccprofile=page.tags.valueof(34675), metadata=None,
            )


def resize_document(source, output, width, height):
    destination = Path(output)
    resize = _resize_pdf if Path(source).suffix.lower() == ".pdf" else _resize_tiff
    with _document_lock:
        with NamedTemporaryFile(dir=destination.parent, delete=False, suffix=".tmp") as temp:
            path = Path(temp.name)
        try:
            resize(source, path, width, height)
            path.replace(destination)
        finally:
            path.unlink(missing_ok=True)


def document_preview(path, limit):
    with _document_lock, fitz.open(path) as doc:
        if doc.needs_pass or not doc.page_count:
            raise ValueError("Документ недоступен")
        page = doc[0]
        rect = page.rect
        scale = limit / max(rect.width, rect.height)
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=True)
        if doc.is_pdf:
            size = tuple(round(length * 300 / 72) for length in (rect.width, rect.height))
            dpi = "300 (рендер PDF)"
        else:
            with tifffile.TiffFile(path) as tiff:
                frame = tiff.pages[0]
                size = frame.imagewidth, frame.imagelength
                unit = frame.tags.valueof(296, default=2)
                dpi = "не указано"
                if unit in (2, 3) and 282 in frame.tags and 283 in frame.tags:
                    factor = 2.54 if unit == 3 else 1
                    dpi = " × ".join(
                        f"{num * factor / den:.1f}" if den else "?"
                        for num, den in (frame.tags.valueof(282), frame.tags.valueof(283))
                    )
        return size, dpi, pix.width, pix.height, pix.samples, doc.page_count
