"""Standalone mug-print analysis, packing, preview and export."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps


DPI = 300
PRINT_WIDTH_CM = 21.6
PRINT_HEIGHT_CM = 9.7
PRINT_WIDTH_PX = round(PRINT_WIDTH_CM / 2.54 * DPI)
PRINT_HEIGHT_PX = round(PRINT_HEIGHT_CM / 2.54 * DPI)
SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg"}
Image.MAX_IMAGE_PIXELS = None


def cm_to_px(value: float) -> int:
    return round(value / 2.54 * DPI)


def mm_to_px(value: float) -> int:
    return round(value / 25.4 * DPI)


@dataclass(frozen=True)
class CanvasPreset:
    key: str
    name: str
    width_cm: float
    height_cm: float
    builtin: bool = False

    @property
    def width_px(self) -> int:
        return cm_to_px(self.width_cm)

    @property
    def height_px(self) -> int:
        return cm_to_px(self.height_cm)

@dataclass(frozen=True)
class CanvasMargins:
    left_cm: float = 0.5
    top_cm: float = 0.5
    right_cm: float = 0.5
    bottom_cm: float = 0.5

    @property
    def left_px(self) -> int:
        return cm_to_px(self.left_cm)

    @property
    def top_px(self) -> int:
        return cm_to_px(self.top_cm)

    @property
    def right_px(self) -> int:
        return cm_to_px(self.right_cm)

    @property
    def bottom_px(self) -> int:
        return cm_to_px(self.bottom_cm)

    def content_rect(self, preset: CanvasPreset) -> tuple[int, int, int, int]:
        return self.left_px, self.top_px, preset.width_px - self.right_px, preset.height_px - self.bottom_px


@dataclass(frozen=True)
class PrintItem:
    path: str
    name: str
    source_size: tuple[int, int] = (0, 0)
    content_bbox: tuple[int, int, int, int] | None = None
    error: str = ""


@dataclass(frozen=True)
class Placement:
    item: PrintItem
    x: int
    y: int
    rotation: int

    @property
    def frame_size(self) -> tuple[int, int]:
        if self.rotation == 90:
            return PRINT_HEIGHT_PX, PRINT_WIDTH_PX
        return PRINT_WIDTH_PX, PRINT_HEIGHT_PX

    @property
    def frame_rect(self) -> tuple[int, int, int, int]:
        width, height = self.frame_size
        return self.x, self.y, self.x + width, self.y + height

    @property
    def visible_bbox(self) -> tuple[int, int, int, int]:
        bbox = oriented_bbox(self.item.content_bbox, self.rotation)
        assert bbox is not None
        return self.x + bbox[0], self.y + bbox[1], self.x + bbox[2], self.y + bbox[3]


@dataclass(frozen=True)
class LayoutSheet:
    placements: tuple[Placement, ...]


@dataclass(frozen=True)
class LayoutResult:
    preset: CanvasPreset
    sheets: tuple[LayoutSheet, ...]
    errors: tuple[PrintItem, ...] = ()
    margins: CanvasMargins = CanvasMargins()
    gap_mm: float = 2.0

    @property
    def print_count(self) -> int:
        return sum(len(sheet.placements) for sheet in self.sheets)


def normalize_image(path: str | Path) -> Image.Image:
    """Return an EXIF-aware RGBA image centered in the fixed physical frame."""
    with Image.open(path) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGBA")
    if image.width <= 0 or image.height <= 0:
        raise ValueError("Изображение имеет нулевой размер")
    scale = min(PRINT_WIDTH_PX / image.width, PRINT_HEIGHT_PX / image.height)
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    if size != image.size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    frame = Image.new("RGBA", (PRINT_WIDTH_PX, PRINT_HEIGHT_PX), (0, 0, 0, 0))
    frame.alpha_composite(image, ((PRINT_WIDTH_PX - image.width) // 2, (PRINT_HEIGHT_PX - image.height) // 2))
    return frame


def analyze_print(path: str | Path) -> PrintItem:
    source = Path(path)
    if source.suffix.casefold() not in SUPPORTED_EXTENSIONS:
        return PrintItem(str(source), source.name, error="Поддерживаются только PNG и JPG")
    try:
        with Image.open(source) as opened:
            transposed = ImageOps.exif_transpose(opened)
            source_size = transposed.size
        normalized = normalize_image(source)
        bbox = normalized.getchannel("A").getbbox()
        if bbox is None:
            return PrintItem(str(source), source.name, source_size, error="Изображение полностью прозрачное")
        return PrintItem(str(source.resolve()), source.name, source_size, tuple(bbox))
    except (OSError, ValueError) as error:
        return PrintItem(str(source), source.name, error=f"Не удалось прочитать: {error}")


def analyze_prints(paths) -> list[PrintItem]:
    return [analyze_print(path) for path in paths]


def oriented_bbox(
    bbox: tuple[int, int, int, int] | None,
    rotation: int,
) -> tuple[int, int, int, int] | None:
    if bbox is None:
        return None
    left, top, right, bottom = bbox
    if rotation == 90:
        return PRINT_HEIGHT_PX - bottom, left, PRINT_HEIGHT_PX - top, right
    return left, top, right, bottom


def _frame_size(rotation: int) -> tuple[int, int]:
    return (PRINT_HEIGHT_PX, PRINT_WIDTH_PX) if rotation == 90 else (PRINT_WIDTH_PX, PRINT_HEIGHT_PX)


def _overlap(first: Placement, second: Placement, gap: int) -> bool:
    left_a, top_a, right_a, bottom_a = first.frame_rect
    left_b, top_b, right_b, bottom_b = second.frame_rect
    return not (
        right_a + gap <= left_b
        or right_b + gap <= left_a
        or bottom_a + gap <= top_b
        or bottom_b + gap <= top_a
    )


def _is_opposite_edges_pair(placements: tuple[Placement, ...], preset: CanvasPreset) -> bool:
    if len(placements) != 2:
        return False
    portrait = preset.height_px > preset.width_px
    landscape = preset.width_px > preset.height_px
    rotations = {placement.rotation for placement in placements}
    return (portrait and rotations == {90}) or (landscape and rotations == {0})


def _sheet_spacing_allowed(placements: tuple[Placement, ...], preset: CanvasPreset, gap: int) -> bool:
    required_gap = 0 if _is_opposite_edges_pair(placements, preset) else gap
    return all(
        not _overlap(first, second, required_gap)
        for index, first in enumerate(placements)
        for second in placements[index + 1:]
    )


def _orientation_mix_allowed(existing: tuple[Placement, ...], placement: Placement, preset: CanvasPreset) -> bool:
    rotations = [value.rotation for value in existing] + [placement.rotation]
    if preset.height_px > preset.width_px:
        if rotations.count(0) >= 2 and 90 in rotations:
            return False
        if rotations.count(90) >= 2 and len(rotations) > 2:
            return False
    elif preset.width_px > preset.height_px:
        if rotations.count(0) >= 2 and len(rotations) > 2:
            return False
    return True


def _placement_overhang(placement: Placement, preset: CanvasPreset) -> int:
    left, top, right, bottom = placement.frame_rect
    return max(0, -left) + max(0, -top) + max(0, right - preset.width_px) + max(0, bottom - preset.height_px)


def _sheet_capacity(preset: CanvasPreset) -> int | None:
    dimensions = sorted((round(preset.width_cm, 2), round(preset.height_cm, 2)))
    return 4 if dimensions == [29.7, 42.0] else None


def _common_centered_position(
    target: int,
    ranges: tuple[tuple[int, int], ...],
) -> int | None:
    minimum = max(value[0] for value in ranges)
    maximum = min(value[1] for value in ranges)
    if minimum > maximum:
        return None
    return max(minimum, min(target, maximum))


def _special_pair_axis_position(
    placements: tuple[Placement, ...],
    preset: CanvasPreset,
    margins: CanvasMargins,
) -> int | None:
    if not _is_opposite_edges_pair(placements, preset):
        return None
    safe_left, safe_top, safe_right, safe_bottom = margins.content_rect(preset)
    bboxes = tuple(oriented_bbox(value.item.content_bbox, value.rotation) for value in placements)
    assert all(value is not None for value in bboxes)
    if preset.height_px > preset.width_px:
        frame_height = placements[0].frame_size[1]
        return _common_centered_position(
            round((preset.height_px - frame_height) / 2),
            tuple((safe_top - value[1], safe_bottom - value[3]) for value in bboxes),
        )
    frame_width = placements[0].frame_size[0]
    return _common_centered_position(
        round((preset.width_px - frame_width) / 2),
        tuple((safe_left - value[0], safe_right - value[2]) for value in bboxes),
    )


def _candidate_placements(
    item: PrintItem,
    existing: tuple[Placement, ...],
    preset: CanvasPreset,
    margins: CanvasMargins,
    gap_px: int,
) -> list[Placement]:
    candidates: list[Placement] = []
    safe_left, safe_top, safe_right, safe_bottom = margins.content_rect(preset)
    for rotation in (0, 90):
        bbox = oriented_bbox(item.content_bbox, rotation)
        if bbox is None:
            continue
        frame_width, frame_height = _frame_size(rotation)
        min_x, max_x = safe_left - bbox[0], safe_right - bbox[2]
        min_y, max_y = safe_top - bbox[1], safe_bottom - bbox[3]
        if min_x > max_x or min_y > max_y:
            continue
        xs = {min_x, max_x, 0, (safe_left + safe_right - frame_width) // 2}
        ys = {min_y, max_y, 0, (safe_top + safe_bottom - frame_height) // 2}
        for placed in existing:
            left, top, right, bottom = placed.frame_rect
            xs.update((right + gap_px, left - gap_px - frame_width))
            ys.update((bottom + gap_px, top - gap_px - frame_height))
        for x in sorted(value for value in xs if min_x <= value <= max_x):
            for y in sorted(value for value in ys if min_y <= value <= max_y):
                placement = Placement(item, x, y, rotation)
                if not _orientation_mix_allowed(existing, placement, preset):
                    continue
                combined = existing + (placement,)
                if not _sheet_spacing_allowed(combined, preset, gap_px):
                    continue
                if _is_opposite_edges_pair(combined, preset) and _special_pair_axis_position(combined, preset, margins) is None:
                    continue
                visible = placement.visible_bbox
                if visible[0] < safe_left or visible[1] < safe_top or visible[2] > safe_right or visible[3] > safe_bottom:
                    continue
                candidates.append(placement)
    candidates.sort(key=lambda value: (_placement_overhang(value, preset), value.y, value.x, value.rotation))
    return candidates[:32]


def _feasible_orientation_count(item: PrintItem, preset: CanvasPreset, margins: CanvasMargins) -> int:
    count = 0
    safe_left, safe_top, safe_right, safe_bottom = margins.content_rect(preset)
    for rotation in (0, 90):
        bbox = oriented_bbox(item.content_bbox, rotation)
        if bbox is None:
            continue
        min_y, max_y = safe_top - bbox[1], safe_bottom - bbox[3]
        min_x, max_x = safe_left - bbox[0], safe_right - bbox[2]
        if min_x <= max_x and min_y <= max_y:
            count += 1
    return count


def _state_key(sheets: tuple[tuple[Placement, ...], ...]) -> tuple:
    return tuple(
        tuple(sorted((item.item.path, item.x, item.y, item.rotation) for item in sheet))
        for sheet in sheets
    )


def _state_score(sheets: tuple[tuple[Placement, ...], ...], preset: CanvasPreset) -> tuple:
    counts = [len(sheet) for sheet in sheets]
    rotations = sum(item.rotation == 90 for sheet in sheets for item in sheet)
    overhang = sum(_placement_overhang(item, preset) for sheet in sheets for item in sheet)
    position = sum(max(0, item.y) + max(0, item.x) for sheet in sheets for item in sheet)
    return len(sheets), -sum(value * value for value in counts), rotations, overhang, position, _state_key(sheets)


def _align_sheet_on_canvas_axes(
    sheet: LayoutSheet,
    preset: CanvasPreset,
    margins: CanvasMargins,
) -> LayoutSheet:
    """Align frames on canvas axes without moving visible pixels outside margins."""
    if not sheet.placements:
        return sheet
    if len(sheet.placements) == 1 and sheet.placements[0].rotation == 90:
        placement = sheet.placements[0]
        safe_left, _safe_top, _safe_right, _safe_bottom = margins.content_rect(preset)
        shift = safe_left - placement.visible_bbox[0]
        return LayoutSheet((replace(placement, x=placement.x + shift),))
    portrait = preset.height_px > preset.width_px
    if len(sheet.placements) == 2 and portrait and all(value.rotation == 90 for value in sheet.placements):
        left, right = sorted(sheet.placements, key=lambda value: (value.x, value.item.path.casefold()))
        safe_left, _safe_top, safe_right, _safe_bottom = margins.content_rect(preset)
        left_bbox = oriented_bbox(left.item.content_bbox, left.rotation)
        right_bbox = oriented_bbox(right.item.content_bbox, right.rotation)
        assert left_bbox is not None and right_bbox is not None
        frame_width, _frame_height = left.frame_size
        left_min, left_max = safe_left - left_bbox[0], safe_right - left_bbox[2]
        right_min, right_max = safe_left - right_bbox[0], safe_right - right_bbox[2]
        left = replace(left, x=max(left_min, min(0, left_max)))
        right = replace(right, x=max(right_min, min(preset.width_px - frame_width, right_max)))
        if not _overlap(left, right, 0):
            centered_y = _special_pair_axis_position((left, right), preset, margins)
            if centered_y is not None:
                left = replace(left, y=centered_y)
                right = replace(right, y=centered_y)
            return LayoutSheet((left, right))
    landscape = preset.width_px > preset.height_px
    if len(sheet.placements) == 2 and landscape and all(value.rotation == 0 for value in sheet.placements):
        top, bottom = sorted(sheet.placements, key=lambda value: (value.y, value.item.path.casefold()))
        _safe_left, safe_top, _safe_right, safe_bottom = margins.content_rect(preset)
        top_bbox = oriented_bbox(top.item.content_bbox, top.rotation)
        bottom_bbox = oriented_bbox(bottom.item.content_bbox, bottom.rotation)
        assert top_bbox is not None and bottom_bbox is not None
        _frame_width, frame_height = top.frame_size
        top_min, top_max = safe_top - top_bbox[1], safe_bottom - top_bbox[3]
        bottom_min, bottom_max = safe_top - bottom_bbox[1], safe_bottom - bottom_bbox[3]
        top = replace(top, y=max(top_min, min(0, top_max)))
        bottom = replace(bottom, y=max(bottom_min, min(preset.height_px - frame_height, bottom_max)))
        if not _overlap(top, bottom, 0):
            centered_x = _special_pair_axis_position((top, bottom), preset, margins)
            if centered_x is not None:
                top = replace(top, x=centered_x)
                bottom = replace(bottom, x=centered_x)
            return LayoutSheet((top, bottom))
    frame_left = min(placement.frame_rect[0] for placement in sheet.placements)
    frame_right = max(placement.frame_rect[2] for placement in sheet.placements)
    desired_shift = round((preset.width_px - frame_left - frame_right) / 2)
    safe_left, _safe_top, safe_right, _safe_bottom = margins.content_rect(preset)
    minimum_shift = max(safe_left - placement.visible_bbox[0] for placement in sheet.placements)
    maximum_shift = min(safe_right - placement.visible_bbox[2] for placement in sheet.placements)
    if minimum_shift > maximum_shift:
        return sheet
    shift = max(minimum_shift, min(desired_shift, maximum_shift))
    if not shift:
        return sheet
    return LayoutSheet(tuple(replace(placement, x=placement.x + shift) for placement in sheet.placements))


def pack_prints(
    items: list[PrintItem],
    preset: CanvasPreset,
    margins: CanvasMargins = CanvasMargins(),
    *,
    gap_mm: float = 2.0,
    forced_solo_paths=(),
    beam_width: int = 96,
) -> LayoutResult:
    invalid = [item for item in items if item.error or item.content_bbox is None]
    valid = [item for item in items if not item.error and item.content_bbox is not None]
    safe_left, safe_top, safe_right, safe_bottom = margins.content_rect(preset)
    margins_valid = all(value >= 0 for value in (margins.left_cm, margins.top_cm, margins.right_cm, margins.bottom_cm))
    gap_px = mm_to_px(gap_mm)
    preset_valid = preset.width_px > 0 and preset.height_px > 0 and gap_mm >= 0
    if not preset_valid or not margins_valid or safe_left >= safe_right or safe_top >= safe_bottom:
        message = "Некорректный пресет холста" if not preset_valid else "Поля не оставляют рабочей области холста"
        invalid.extend(replace(item, error=message) for item in valid)
        return LayoutResult(preset, (), tuple(invalid), margins, gap_mm)

    forced_solo_keys = {str(Path(path)).casefold() for path in forced_solo_paths}
    placeable: list[PrintItem] = []
    for item in valid:
        if _candidate_placements(item, (), preset, margins, gap_px):
            placeable.append(item)
        else:
            invalid.append(replace(item, error="Видимая область не помещается на выбранный холст"))

    solo = [item for item in placeable if item.path.casefold() in forced_solo_keys]
    def restrictiveness(item: PrintItem) -> tuple:
        orientations = _feasible_orientation_count(item, preset, margins)
        bbox = item.content_bbox or (0, 0, 0, 0)
        area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
        return orientations, -area, item.path.casefold()

    ordered = sorted(
        (item for item in placeable if item.path.casefold() not in forced_solo_keys),
        key=restrictiveness,
    )
    sheet_capacity = _sheet_capacity(preset)
    states: list[tuple[tuple[Placement, ...], ...]] = [()]
    for item in ordered:
        expanded: list[tuple[tuple[Placement, ...], ...]] = []
        for state in states:
            for sheet_index, sheet in enumerate(state):
                if sheet_capacity is not None and len(sheet) >= sheet_capacity:
                    continue
                for placement in _candidate_placements(item, sheet, preset, margins, gap_px):
                    sheets = list(state)
                    sheets[sheet_index] = sheet + (placement,)
                    expanded.append(tuple(sheets))
            for placement in _candidate_placements(item, (), preset, margins, gap_px):
                expanded.append(state + ((placement,),))
        unique = {}
        for state in expanded:
            key = _state_key(state)
            if key not in unique:
                unique[key] = state
        states = sorted(unique.values(), key=lambda value: _state_score(value, preset))[:beam_width]
        if not states:
            invalid.append(replace(item, error="Не удалось построить раскладку"))
            break

    best = min(states, key=lambda value: _state_score(value, preset)) if states else ()
    regular_sheets = tuple(
        LayoutSheet(tuple(sorted(sheet, key=lambda value: (value.y, value.x, value.item.path.casefold()))))
        for sheet in sorted(best, key=lambda value: (-len(value), tuple(item.item.path.casefold() for item in value)))
    )
    solo_sheets = tuple(
        LayoutSheet((_candidate_placements(item, (), preset, margins, gap_px)[0],))
        for item in sorted(solo, key=lambda value: value.path.casefold())
    )
    sheets = tuple(
        _align_sheet_on_canvas_axes(sheet, preset, margins)
        for sheet in regular_sheets + solo_sheets
    )
    return LayoutResult(preset, sheets, tuple(invalid), margins, gap_mm)


def _paste_clipped(canvas: Image.Image, image: Image.Image, x: int, y: int) -> None:
    left = max(0, -x)
    top = max(0, -y)
    right = min(image.width, canvas.width - x)
    bottom = min(image.height, canvas.height - y)
    if right <= left or bottom <= top:
        return
    clipped = image.crop((left, top, right, bottom))
    canvas.alpha_composite(clipped, (x + left, y + top))


def render_sheet(sheet: LayoutSheet, preset: CanvasPreset) -> Image.Image:
    canvas = Image.new("RGBA", (preset.width_px, preset.height_px), (0, 0, 0, 0))
    for placement in sheet.placements:
        image = normalize_image(placement.item.path)
        if placement.rotation == 90:
            image = image.transpose(Image.Transpose.ROTATE_270)
        _paste_clipped(canvas, image, placement.x, placement.y)
    return canvas


def render_sheet_preview(
    sheet: LayoutSheet,
    preset: CanvasPreset,
    margins: CanvasMargins = CanvasMargins(),
    max_size: tuple[int, int] = (920, 680),
) -> Image.Image:
    scale = min(max_size[0] / preset.width_px, max_size[1] / preset.height_px, 1.0)
    preview_size = (max(1, round(preset.width_px * scale)), max(1, round(preset.height_px * scale)))
    canvas = Image.new("RGBA", preview_size, (246, 247, 249, 255))
    draw = ImageDraw.Draw(canvas)
    safe = margins.content_rect(preset)
    draw.rectangle(tuple(round(value * scale) for value in safe), outline="#7b8491", width=2)
    colours = ("#ef5350", "#00c853", "#42a5f5", "#ab47bc", "#ff9800")
    for index, placement in enumerate(sheet.placements):
        image = normalize_image(placement.item.path)
        if placement.rotation == 90:
            image = image.transpose(Image.Transpose.ROTATE_270)
        scaled = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)
        x, y = round(placement.x * scale), round(placement.y * scale)
        _paste_clipped(canvas, scaled, x, y)
        left, top, right, bottom = placement.frame_rect
        colour = colours[index % len(colours)]
        draw.rectangle((round(left * scale), round(top * scale), round(right * scale) - 1, round(bottom * scale) - 1), outline=colour, width=2)
        visible = placement.visible_bbox
        draw.rectangle(tuple(round(value * scale) for value in visible), outline="#20252d", width=1)
    return canvas


def validate_output_basename(value: str) -> str:
    name = value.strip()
    if name.casefold().endswith(".png"):
        name = name[:-4].rstrip()
    if not name:
        raise ValueError("Укажите итоговое имя файлов")
    if any(character in name for character in '/\\:*?"<>|'):
        raise ValueError("Итоговое имя содержит недопустимые символы")
    if name in {".", ".."}:
        raise ValueError("Некорректное итоговое имя")
    return name


def export_layout(result: LayoutResult, directory: str | Path, base_name: str = "Автораскладка") -> list[Path]:
    if result.errors:
        raise ValueError("Экспорт заблокирован: исправьте ошибки исходных файлов")
    destination = Path(directory)
    destination.mkdir(parents=True, exist_ok=True)
    base_name = validate_output_basename(base_name)
    outputs: list[Path] = []
    for index, sheet in enumerate(result.sheets, 1):
        target = destination / f"{base_name}_{index:03d}.png"
        image = render_sheet(sheet, result.preset)
        descriptor, temporary = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".png", dir=destination)
        os.close(descriptor)
        try:
            image.save(temporary, format="PNG", dpi=(DPI, DPI))
            os.replace(temporary, target)
        except Exception:
            Path(temporary).unlink(missing_ok=True)
            raise
        outputs.append(target)
    return outputs
