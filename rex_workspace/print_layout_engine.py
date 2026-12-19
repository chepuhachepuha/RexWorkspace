"""Contour nesting for transparent raster artwork and PDF pages at 300 dpi."""
from __future__ import annotations

import math
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import fitz
import numpy as np
from PIL import Image, ImageOps

from .mug_layout_engine import CanvasMargins, CanvasPreset, DPI, PrintItem, cm_to_px, validate_output_basename


_READ_ERRORS = (OSError, ValueError, RuntimeError, EOFError, cv2.error,
                getattr(getattr(fitz, "mupdf", None), "FzErrorBase", RuntimeError))


@dataclass(frozen=True)
class PrintPage(PrintItem):
    page_index: int = 0


@dataclass(frozen=True)
class PrintPlacement:
    item: PrintPage
    x: int
    y: int
    rotation: float
    width: int
    height: int
    preview: Image.Image = field(compare=False, repr=False)
    outlines: tuple = field(compare=False, repr=False)


@dataclass(frozen=True)
class PrintSheet:
    placements: tuple[PrintPlacement, ...]
    height_px: int

    @property
    def height_cm(self):
        return self.height_px * 2.54 / DPI


@dataclass(frozen=True)
class PrintResult:
    preset: CanvasPreset
    margins: CanvasMargins
    sheets: tuple[PrintSheet, ...]
    errors: tuple[PrintItem, ...]
    gap_mm: float
    page_counts: dict[str, int] = field(default_factory=dict)

    @property
    def print_count(self):
        return sum(len(sheet.placements) for sheet in self.sheets)

    def export_filenames(self, base_name, output_format):
        name = validate_output_basename(base_name)
        width_m = self.preset.width_cm / 100
        return [
            f"{name}_{index:03d}_w_{width_m:.2f}m_h_{sheet.height_cm / 100:.2f}m.{output_format.lower()}"
            for index, sheet in enumerate(self.sheets, 1)
        ]


@dataclass(eq=False)
class _Source:
    item: PrintPage
    alpha: np.ndarray
    thumbnail: Image.Image
    angles: tuple[float, ...]
    area: int


def _stamp(path):
    stat = Path(path).stat()
    return stat.st_size, stat.st_mtime_ns


def _hull(alpha):
    # Include the four corners of the pixel squares, not just their centres.
    outlines, _ = cv2.findContours(alpha, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    points = cv2.convexHull(np.concatenate(outlines)).reshape(-1, 2)
    corners = points[:, None, :] + np.array([(0, 0), (0, 1), (1, 0), (1, 1)], np.int32)
    return cv2.convexHull(corners.reshape(-1, 2)).reshape(-1, 2).astype(float)


def _fit_angles(hull, width, height):
    """Find feasible angles even when a narrow interval falls between search samples.

    Between successive edge directions the four supporting vertices are fixed.
    Each extent is a*cos(t)+b*sin(t), so only its crossings with the limits
    and the interval endpoints can change feasibility.
    """
    edges = np.roll(hull, -1, axis=0) - hull
    directions = np.arctan2(edges[:, 1], edges[:, 0]) % (math.pi / 2)
    breaks = np.unique(np.r_[0., directions, directions + math.pi / 2, math.pi])
    for lo, hi in zip(breaks, breaks[1:]):
        mid = (lo + hi) / 2
        c, s = math.cos(mid), math.sin(mid)
        x, y = hull[:, 0], hull[:, 1]
        u, v = x*c + y*s, y*c - x*s
        dx, dy = hull[u.argmax()] - hull[u.argmin()]
        ex, ey = hull[v.argmax()] - hull[v.argmin()]
        limits = ((dx, dy, width), (ey, -ex, height))
        candidates = [lo, hi]
        for a, b, limit in limits:
            radius = math.hypot(a, b)
            if radius > limit:
                center = math.atan2(b, a) % math.tau
                offset = math.acos(limit / radius)
                for theta in (center - offset, center + offset):
                    theta %= math.tau
                    if lo < theta < hi:
                        candidates.append(theta)
        candidates.sort()
        candidates += [(a+b)/2 for a, b in zip(candidates, candidates[1:])]
        for theta in candidates:
            if all(a*math.cos(theta)+b*math.sin(theta) <= limit+1e-7 for a, b, limit in limits):
                yield math.degrees(theta) % 180


def _solid_mask(alpha):
    """Reserve enclosed holes while keeping recesses connected to the outside."""
    # A transparent border gives the flood fill a seed even for a tight crop.
    outside = np.pad((alpha != 0).astype(np.uint8), 1)
    cv2.floodFill(outside, None, (0, 0), 2, flags=4)
    holes = outside[1:-1, 1:-1] == 0
    if not holes.any():
        return alpha
    mask = alpha.copy()
    mask[holes] = 255
    return mask


def _page_image(page, *, tiff=False):
    rect = page.rect
    if tiff:
        # TIFF resolution tags may differ from the print DPI. Decode the actual
        # pixel dimensions of this frame, even for separated CMYK + ExtraSamples.
        info = page.get_image_info()
        if len(info) != 1:
            raise ValueError("Не удалось определить размеры страницы TIFF")
        width, height = info[0]["width"], info[0]["height"]
    else:
        # Match CanvasPreset rounding for fractional PDF page dimensions.
        width, height = (max(1, round(length * DPI / 72)) for length in (rect.width, rect.height))
    matrix = fitz.Matrix(width / rect.width, height / rect.height)
    pix = page.get_pixmap(matrix=matrix, colorspace=fitz.csRGB, alpha=True)
    # MuPDF's colour channels are already multiplied by alpha.
    return Image.frombytes("RGBa", (pix.width, pix.height), pix.samples).convert("RGBA")


@contextmanager
def _tiff_pages(path):
    """MuPDF handles five-channel TIFFs unsupported by Pillow and OpenCV."""
    with fitz.open(path, filetype="tiff") as document:
        if not document.page_count:
            raise ValueError("В TIFF нет доступных страниц")
        yield document.page_count, lambda index: _page_image(document[index], tiff=True)


@contextmanager
def _open_pages(path):
    """Use the same decoder and frame index during layout and final rendering."""
    suffix = Path(path).suffix.casefold()
    if suffix == ".pdf":
        with fitz.open(path) as document:
            if not document.is_pdf or not document.page_count:
                raise ValueError("В PDF нет доступных страниц")
            if document.needs_pass:
                raise ValueError("PDF защищён паролем")
            yield document.page_count, lambda index: _page_image(document[index])
        return

    try:
        original = Image.open(path, formats=["PNG", "TIFF", "JPEG", "WEBP", "BMP"])
    except Image.UnidentifiedImageError:
        if suffix not in (".tif", ".tiff"):
            raise
        with _tiff_pages(path) as pages:
            yield pages
        return

    with original:
        def read_frame(index):
            try:
                original.seek(index)
                if original.format == "JPEG":
                    return ImageOps.exif_transpose(original).convert("RGBA")
                return original.convert("RGBA")
            except (OSError, ValueError):
                if original.format != "TIFF":
                    raise
                with _tiff_pages(path) as (_, read_tiff):
                    return read_tiff(index)

        yield original.n_frames if original.format == "TIFF" else 1, read_frame


def _read(path, rgba, page_index, count, stamp, bounds, maximum):
    box = rgba.getbbox()
    if not box:
        raise ValueError("Нет видимого рисунка")
    name = Path(path).name
    if count > 1:
        name += f" · стр. {page_index+1}"
    item = PrintPage(str(path), name, rgba.size, box, source_stamp=stamp, page_index=page_index)
    cropped = rgba.crop(box)
    alpha = _solid_mask(np.asarray(cropped.getchannel("A")))
    h, w = alpha.shape
    hull = _hull(alpha)
    angles = list(range(0, 360, 15))
    for size, message in ((maximum, "Превышен максимальный размер"), (bounds, "Не помещается в поля листа")):
        if (w <= size[0] and h <= size[1]) or (h <= size[0] and w <= size[1]):
            continue
        fits = _fit_angles(hull, *size)
        first = next(fits, None)
        if first is None:
            raise ValueError(message)
        angles.append(first)
        # A boundary angle can gain one pixel through interpolation.
        # Also try the middle of the first feasible interval.
        for candidate in fits:
            if candidate > first + 1e-7:
                angles.append((first+candidate)/2)
                break
    # Align long straight edges, including those at non-integer angles.
    edges = np.roll(hull, -1, axis=0) - hull
    for dx, dy in edges[np.argsort(np.sum(edges**2, axis=1))[-3:]]:
        angle = math.degrees(math.atan2(dy, dx)) % 90
        angles.extend(angle + k for k in (0, 90, 180, 270))
    cropped.thumbnail((640, 640), Image.Resampling.LANCZOS)
    return _Source(item, alpha, cropped, tuple(dict.fromkeys(angles)), cv2.countNonZero(alpha))


def _rotate(image, angle):
    if angle % 90 == 0:
        return np.ascontiguousarray(np.rot90(image, int(angle // 90)))
    h, w = image.shape[:2]
    matrix = cv2.getRotationMatrix2D(((w-1)/2, (h-1)/2), angle, 1.)
    c, s = abs(matrix[0, 0]), abs(matrix[0, 1])
    width, height = math.ceil(w*c + h*s), math.ceil(w*s + h*c)
    matrix[:, 2] += ((width-w)/2, (height-h)/2)
    rotated = cv2.warpAffine(image, matrix, (width, height), flags=cv2.INTER_LINEAR)
    x, y, w, h = cv2.boundingRect((rotated > 0).astype(np.uint8) if rotated.ndim == 2 else rotated[:, :, 3])
    return rotated[y:y+h, x:x+w]


def _artwork(image, angle):
    if not angle:
        return image
    # Premultiply to avoid bleeding the colours of fully transparent pixels.
    pixels = _rotate(np.asarray(image.convert("RGBa" if angle % 90 else "RGBA")), angle)
    result = Image.fromarray(pixels)
    if angle % 90:
        result = Image.frombytes("RGBa", result.size, result.tobytes()).convert("RGBA")
    return result


def _preview_placement(source, x, y, angle, width, height):
    preview = _artwork(source.thumbnail, angle)
    alpha = np.asarray(preview.getchannel("A"))
    # Suppress faint ringing from thumbnail resampling only on the display stroke.
    mask = (alpha > int(alpha.max()) // 10).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    outlines = tuple(cv2.approxPolyDP(c, .65, True).reshape(-1, 2).tolist() for c in contours)
    return PrintPlacement(source.item, x, y, angle, width, height, preview, outlines)


def _exclusion(alpha, gap):
    """Forbidden pixel centres, with Euclidean clearance between *pixel edges*."""
    mask = (alpha > 0).astype(np.uint8) * 255
    if gap <= 0:
        return mask
    radius = math.ceil(gap)
    mask = cv2.copyMakeBorder(mask, radius, radius, radius, radius, cv2.BORDER_CONSTANT)
    # The 3x3 expansion accounts for both half-pixel extents in each axis.
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    distances = cv2.distanceTransform(cv2.bitwise_not(mask), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    return (distances < gap).astype(np.uint8) * 255


def _overlaps(alpha, x, y, obstacles):
    h, w = alpha.shape
    for ox, oy, other in obstacles:
        left, top = max(x, ox), max(y, oy)
        right, bottom = min(x+w, ox+other.shape[1]), min(y+h, oy+other.shape[0])
        if left < right and top < bottom:
            a = alpha[top-y:bottom-y, left-x:right-x]
            b = other[top-oy:bottom-oy, left-ox:right-ox]
            if cv2.countNonZero(cv2.bitwise_and(a, b)):
                return True
    return False


def _small(mask, width, height):
    # Keep faint edges and isolated dots when reducing the search grid.
    return cv2.resize((mask > 0).astype(np.float32), (width, height), interpolation=cv2.INTER_AREA)


class _Board:
    def __init__(self, bounds, gap, step):
        self.width, self.height = bounds
        self.gap = gap
        self.step = step
        self.grid = np.zeros((math.ceil(self.height/step), math.ceil(self.width/step)), np.float32)
        self.obstacles = []
        self.placed = []
        self.bottom = self.right = self.area = 0

    def _options(self, small, angles):
        rows, cols = self.grid.shape
        options = []
        for angle in angles:
            shape = _rotate(small, angle)
            h, w = shape.shape
            if not h or not w or w > cols or h > rows:
                continue
            if not self.placed:
                options.append(((h, w, 0, 0), angle, 0, 0))
                continue
            # Both masks reserve the interiors of closed contours.
            hits = cv2.matchTemplate(self.grid, shape, cv2.TM_CCORR)
            ys, xs = np.where(hits < .05)
            if not len(xs):
                continue
            bottoms = np.maximum(ys+h, self.bottom/self.step)
            rights = np.maximum(xs+w, self.right/self.step)
            scores = bottoms * (cols+1) + rights + ys/(rows+1) + xs/(cols+1)**2
            for _ in range(3):
                i = scores.argmin()
                if not np.isfinite(scores[i]):
                    break
                x, y = int(xs[i]), int(ys[i])
                options.append(((bottoms[i], rights[i], y, x), angle, x*self.step, y*self.step))
                scores[(abs(xs-x) <= 1) & (abs(ys-y) <= 1)] = np.inf
        return sorted(options, key=lambda option: option[0])

    def _position(self, mask, x, y):
        h, w = mask.shape
        mx, my = self.width-w, self.height-h
        if min(mx, my) < 0 or not w or not h:
            return None
        x, y = min(x, mx), min(y, my)
        # Refine coarse positions against the actual rotated pixels.
        offsets = [(0, 0)]
        if self.obstacles:
            for d in (1, self.step//2, self.step, self.step*2):
                offsets.extend(((d, 0), (0, d), (d, d), (-d, 0), (0, -d)))
        for dx, dy in offsets:
            px, py = x+dx, y+dy
            if not (0 <= px <= mx and 0 <= py <= my) or _overlaps(mask, px, py, self.obstacles):
                continue
            distance = self.step
            while distance:
                if py >= distance and not _overlaps(mask, px, py-distance, self.obstacles):
                    py -= distance
                if px >= distance and not _overlaps(mask, px-distance, py, self.obstacles):
                    px -= distance
                distance //= 2
            return px, py
        return None

    def _contacts(self, source):
        """Try exact rectangular contacts if a sub-grid gap disappears on reduction."""
        pad = math.ceil(self.gap)
        for angle in (0, 90):
            h, w = source.alpha.shape
            if angle:
                w, h = h, w
            if w > self.width or h > self.height:
                continue
            for _, x, y, _, width, height in self.placed:
                for px, py in ((x+width+pad, y), (x, y+height+pad)):
                    if px+w <= self.width and py+h <= self.height:
                        yield (), angle, px, py

    def place(self, source, small, cancelled):
        if self.area + source.area > self.width*self.height:
            return False
        options = self._options(small, source.angles)
        if options:
            best = options[0][1]
            fine = self._options(small, [(best+d) % 360 for d in (-7, -3, -1, 1, 3, 7)])
            options = sorted(options + fine, key=lambda option: option[0])
        if not self.placed:
            # Grid rounding can hide an exact fit. Check full-size angles too.
            options.extend(((), a, 0, 0) for a in source.angles)
        else:
            options.extend(self._contacts(source))
        last_angle = None
        for _, angle, x, y in options:
            if cancelled():
                return False
            if angle != last_angle:
                mask = _rotate(source.alpha, angle)
                if angle % 90:
                    # Rasterisation can close a narrow channel after rotation.
                    mask = _solid_mask(mask)
                last_angle = angle
            position = self._position(mask, x, y)
            if position is None:
                continue
            x, y = position
            h, w = mask.shape
            self.placed.append((source, x, y, angle, w, h))
            self.right = max(self.right, x+w)
            self.bottom = max(self.bottom, y+h)
            self.area += source.area
            padding = math.ceil(self.gap)
            blocked = _exclusion(mask, self.gap)
            self.obstacles.append((x-padding, y-padding, blocked))
            self._update_grid(blocked, x-padding, y-padding)
            return True
        return False

    def _update_grid(self, blocked, x, y):
        step = self.step
        h, w = blocked.shape
        left, top = max(0, x//step), max(0, y//step)
        right = min(self.grid.shape[1], math.ceil((x+w)/step))
        bottom = min(self.grid.shape[0], math.ceil((y+h)/step))
        # Align the reduced mask with the same grid origin as every candidate.
        tile = np.zeros(((bottom-top)*step, (right-left)*step), np.uint8)
        dx, dy = x-left*step, y-top*step
        region = tile[max(0, dy):dy+h, max(0, dx):dx+w]
        region[:] = blocked[max(0, -dy):max(0, -dy)+region.shape[0],
                            max(0, -dx):max(0, -dx)+region.shape[1]]
        grid = self.grid[top:bottom, left:right]
        np.maximum(grid, _small(tile, right-left, bottom-top), out=grid)


def _pack(sources, bounds, gap, cancelled):
    step = max(1, math.ceil(max(bounds)/160))
    boards, errors = [], []
    for source in sources:
        if cancelled():
            return [], []
        h, w = source.alpha.shape
        small = _small(source.alpha, max(1, round(w/step)), max(1, round(h/step)))
        if any(board.place(source, small, cancelled) for board in boards):
            continue
        board = _Board(bounds, gap, step)
        if board.place(source, small, cancelled):
            boards.append(board)
        else:
            errors.append(PrintItem(source.item.path, source.item.name,
                                    error=f"{source.item.name} · не удалось разместить при 300 DPI"))
    for board in boards:
        board.obstacles.clear()
    return boards, errors


def pack_prints(paths, preset, margins=CanvasMargins(), gap_mm=2., max_width_cm=None,
                max_height_cm=None, cancelled=lambda: False):
    left, top, right, bottom = margins.content_rect(preset)
    bounds = right-left, bottom-top
    if min(bounds) <= 0 or gap_mm < 0 or min(left, top, preset.width_px-right, preset.height_px-bottom) < 0:
        raise ValueError("Проверьте поля и зазор в настройках холста")
    maximum = (cm_to_px(max_width_cm) if max_width_cm else preset.width_px,
               cm_to_px(max_height_cm) if max_height_cm else preset.height_px)
    gap = gap_mm * DPI / 25.4
    sources, errors, page_counts = [], [], {}
    for path in paths:
        if cancelled():
            return None
        try:
            stamp = _stamp(path)
            with _open_pages(path) as (count, read_page):
                page_counts[str(path)] = count
                for index in range(count):
                    if cancelled():
                        return None
                    try:
                        sources.append(_read(path, read_page(index), index, count, stamp, bounds, maximum))
                    except _READ_ERRORS as exc:
                        prefix = f"Стр. {index+1} · " if count > 1 else ""
                        errors.append(PrintItem(str(path), Path(path).name, error=prefix + str(exc)))
        except _READ_ERRORS as exc:
            errors.append(PrintItem(str(path), Path(path).name, error=str(exc)))
    sources.sort(key=lambda src: max(src.alpha.shape), reverse=True)
    boards, failures = _pack(sources, bounds, gap, cancelled)
    lower_bound = math.ceil(sum(src.area for src in sources)/(bounds[0]*bounds[1]))
    if not failures and len(boards) > lower_bound and not cancelled():
        alternate = sorted(sources, key=lambda src: src.area, reverse=True)
        if alternate != sources:
            other, failed = _pack(alternate, bounds, gap, cancelled)
            if not failed and _score(other) < _score(boards):
                boards = other
    if cancelled():
        return None
    sheets = []
    for board in boards:
        if cancelled():
            return None
        placements = tuple(
            _preview_placement(src, left+x, top+y, angle, w, h)
            for src, x, y, angle, w, h in board.placed
        )
        # board.bottom is the exclusive lower edge of the rotated artwork
        # relative to the printable area. Keep the top and both side margins.
        sheets.append(PrintSheet(placements, top + board.bottom + margins.bottom_px))
    return PrintResult(preset, margins, tuple(sheets), tuple(errors+failures), gap_mm, page_counts)


def _score(boards):
    return len(boards), sum(board.right * board.bottom for board in boards)


def render_sheet(sheet, preset):
    canvas = Image.new("RGBA", (preset.width_px, sheet.height_px))
    for placement in sheet.placements:
        item = placement.item
        if _stamp(item.path) != item.source_stamp:
            raise ValueError(f"Файл изменился, пересчитайте раскладку: {item.name}")
        with _open_pages(item.path) as (_, read_page):
            image = _artwork(read_page(item.page_index).crop(item.content_bbox), placement.rotation)
        if image.size != (placement.width, placement.height) or _stamp(item.path) != item.source_stamp:
            raise ValueError(f"Пересчитайте раскладку: {item.name}")
        canvas.alpha_composite(image, (placement.x, placement.y))
    return canvas


def export_layout(result, directory, base_name, output_format="PNG"):
    if result.errors or not result.sheets:
        raise ValueError("Экспорт заблокирован · проверьте исходные принты")
    if output_format not in ("PNG", "TIFF", "PDF"):
        raise ValueError("Неизвестный формат")
    filenames = result.export_filenames(base_name, output_format)
    destination = Path(directory)
    destination.mkdir(parents=True, exist_ok=True)
    outputs = []
    for sheet, filename in zip(result.sheets, filenames):
        image = render_sheet(sheet, result.preset)
        target = destination / filename
        descriptor, temporary = tempfile.mkstemp(dir=destination, prefix=".print-", suffix=".tmp")
        os.close(descriptor)
        try:
            if output_format == "PDF":
                with fitz.open() as document:
                    page = document.new_page(width=result.preset.width_cm*72/2.54,
                                             height=sheet.height_cm*72/2.54)
                    pixmap = fitz.Pixmap(fitz.csRGB, image.width, image.height,
                                          image.convert("RGBa").tobytes(), True)
                    page.insert_image(page.rect, pixmap=pixmap, keep_proportion=False)
                    document.save(temporary, deflate=True)
            else:
                options = {"compression": "tiff_lzw"} if output_format == "TIFF" else {"compress_level": 3}
                image.save(temporary, format=output_format, dpi=(DPI, DPI), **options)
            os.replace(temporary, target)
            outputs.append(target)
        finally:
            Path(temporary).unlink(missing_ok=True)
    return outputs
