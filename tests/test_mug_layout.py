import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw

from rex_workspace.mug_layout_engine import (
    DPI,
    PRINT_HEIGHT_PX,
    PRINT_WIDTH_PX,
    CanvasMargins,
    CanvasPreset,
    PrintItem,
    analyze_print,
    export_layout,
    normalize_image,
    pack_prints,
    validate_output_basename,
)
from rex_workspace.mug_layout_settings import BUILTIN_PRESETS, MugLayoutPresetStore


class MugLayoutEngineTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def transparent_print(self, name="transparent.png") -> Path:
        path = self.root / name
        image = Image.new("RGBA", (PRINT_WIDTH_PX, PRINT_HEIGHT_PX), (0, 0, 0, 0))
        ImageDraw.Draw(image).rectangle((297, 105, 2253, 1041), fill=(240, 90, 30, 255))
        image.save(path, dpi=(DPI, DPI))
        return path

    def full_print(self, name="full.jpg") -> Path:
        path = self.root / name
        Image.new("RGB", (PRINT_WIDTH_PX, PRINT_HEIGHT_PX), (30, 80, 160)).save(path, quality=95, dpi=(DPI, DPI))
        return path

    def test_transparent_a4_prints_fit_three_without_frame_overlap(self):
        item = analyze_print(self.transparent_print())
        items = [replace(item, path=f"{item.path}#{index}", name=f"{index}.png") for index in range(3)]
        for preset, expected_counts in zip(BUILTIN_PRESETS[:2], ([3], [2, 1])):
            result = pack_prints(items, preset)
            self.assertFalse(result.errors)
            self.assertEqual([len(sheet.placements) for sheet in result.sheets], expected_counts)
            for sheet in result.sheets:
                for placement in sheet.placements:
                    left, top, right, bottom = placement.visible_bbox
                    safe = CanvasMargins().content_rect(preset)
                    self.assertGreaterEqual(left, safe[0])
                    self.assertGreaterEqual(top, safe[1])
                    self.assertLessEqual(right, safe[2])
                    self.assertLessEqual(bottom, safe[3])
                    self.assertGreaterEqual(placement.frame_rect[1], 0)
                    self.assertLessEqual(placement.frame_rect[3], preset.height_px)
                for first_index, first in enumerate(sheet.placements):
                    for second in sheet.placements[first_index + 1:]:
                        l1, t1, r1, b1 = first.frame_rect
                        l2, t2, r2, b2 = second.frame_rect
                        separated = r1 + preset.gap_px <= l2 or r2 + preset.gap_px <= l1 or b1 + preset.gap_px <= t2 or b2 + preset.gap_px <= t1
                        self.assertTrue(separated)

    def test_full_a4_prints_fit_only_two_per_sheet(self):
        item = analyze_print(self.full_print())
        items = [replace(item, path=f"{item.path}#{index}", name=f"{index}.jpg") for index in range(3)]
        portrait = pack_prints(items, BUILTIN_PRESETS[0])
        landscape = pack_prints(items, BUILTIN_PRESETS[1])
        self.assertEqual(sorted(len(sheet.placements) for sheet in portrait.sheets), [1, 2])
        self.assertEqual(sorted(len(sheet.placements) for sheet in landscape.sheets), [1, 2])
        self.assertTrue(all(value.rotation == 90 for sheet in portrait.sheets for value in sheet.placements))
        self.assertTrue(all(value.rotation == 0 for sheet in landscape.sheets for value in sheet.placements))
        for result in (portrait, landscape):
            safe = result.margins.content_rect(result.preset)
            for sheet in result.sheets:
                for placement in sheet.placements:
                    left, top, right, bottom = placement.visible_bbox
                    self.assertGreaterEqual(left, safe[0])
                    self.assertGreaterEqual(top, safe[1])
                    self.assertLessEqual(right, safe[2])
                    self.assertLessEqual(bottom, safe[3])

    def test_margin_forces_rotation_when_fill_crosses_safe_area(self):
        item = analyze_print(self.transparent_print())
        wide = replace(item, content_bbox=(75, 73, 2475, 1073))
        result = pack_prints([wide], BUILTIN_PRESETS[0], CanvasMargins())
        self.assertFalse(result.errors)
        self.assertEqual(result.sheets[0].placements[0].rotation, 90)

    def test_frames_never_overhang_canvas_vertically(self):
        first = analyze_print(self.full_print("first.jpg"))
        second = analyze_print(self.full_print("second.jpg"))
        sparse_path = self.root / "sparse.png"
        sparse = Image.new("RGBA", (2000, 900), (0, 0, 0, 0))
        ImageDraw.Draw(sparse).rectangle((176, 127, 659, 790), fill=(255, 210, 20, 255))
        sparse.save(sparse_path)
        result = pack_prints([first, second, analyze_print(sparse_path)], BUILTIN_PRESETS[0])
        self.assertEqual(len(result.sheets), 2)
        for sheet in result.sheets:
            for placement in sheet.placements:
                self.assertGreaterEqual(placement.frame_rect[1], 0)
                self.assertLessEqual(placement.frame_rect[3], result.preset.height_px)

    def test_forced_solo_print_gets_its_own_sheet(self):
        items = [analyze_print(self.transparent_print(f"print-{index}.png")) for index in range(3)]
        result = pack_prints(items, BUILTIN_PRESETS[0], forced_solo_paths={items[1].path})
        self.assertEqual(len(result.sheets), 2)
        solo_sheets = [sheet for sheet in result.sheets if any(value.item.path == items[1].path for value in sheet.placements)]
        self.assertEqual(len(solo_sheets), 1)
        self.assertEqual(len(solo_sheets[0].placements), 1)
        placement = solo_sheets[0].placements[0]
        self.assertEqual(placement.rotation, 90)
        self.assertLessEqual(abs(placement.frame_rect[0] + placement.frame_rect[2] - result.preset.width_px), 1)

    def test_each_sheet_frame_group_is_centered_on_canvas_vertical_axis(self):
        item = analyze_print(self.full_print())
        items = [replace(item, path=f"{item.path}#{index}", name=f"{index}.jpg") for index in range(2)]
        result = pack_prints(items, BUILTIN_PRESETS[0])
        self.assertEqual(len(result.sheets), 1)
        sheet = result.sheets[0]
        left = min(placement.frame_rect[0] for placement in sheet.placements)
        right = max(placement.frame_rect[2] for placement in sheet.placements)
        self.assertLessEqual(abs(left + right - result.preset.width_px), 1)
        self.assertEqual(sheet.placements[1].frame_rect[0] - sheet.placements[0].frame_rect[2], result.preset.gap_px)

    def test_horizontal_frames_are_centered_on_canvas_vertical_axis(self):
        item = analyze_print(self.transparent_print())
        items = [replace(item, path=f"{item.path}#{index}", name=f"{index}.png") for index in range(3)]
        result = pack_prints(items, BUILTIN_PRESETS[0])
        self.assertFalse(result.errors)
        self.assertEqual(len(result.sheets), 1)
        self.assertTrue(all(placement.rotation == 0 for placement in result.sheets[0].placements))
        for placement in result.sheets[0].placements:
            left, _top, right, _bottom = placement.frame_rect
            self.assertLessEqual(abs(left + right - result.preset.width_px), 1)

    def test_horizontal_centering_is_clamped_by_visible_margins(self):
        preset = BUILTIN_PRESETS[0]
        margins = CanvasMargins(5.0, 0.5, 0.5, 0.5)
        item = PrintItem("asymmetric.png", "asymmetric.png", (2000, 900), (0, 100, 500, 1000))
        result = pack_prints([item], preset, margins)
        self.assertFalse(result.errors)
        placement = result.sheets[0].placements[0]
        safe_left, _top, safe_right, _bottom = margins.content_rect(preset)
        self.assertEqual(placement.visible_bbox[0], safe_left)
        self.assertLessEqual(placement.visible_bbox[2], safe_right)
        self.assertEqual(placement.y, 0)

    def test_invalid_margins_block_layout(self):
        item = analyze_print(self.transparent_print())
        result = pack_prints([item], BUILTIN_PRESETS[0], CanvasMargins(11, 0.5, 11, 0.5))
        self.assertTrue(result.errors)
        self.assertFalse(result.sheets)

    def test_normalization_preserves_proportions_and_fixed_frame(self):
        source = self.root / "wide.png"
        Image.new("RGBA", (800, 200), (255, 0, 0, 255)).save(source)
        normalized = normalize_image(source)
        self.assertEqual(normalized.size, (PRINT_WIDTH_PX, PRINT_HEIGHT_PX))
        bbox = normalized.getchannel("A").getbbox()
        self.assertEqual(bbox[2] - bbox[0], PRINT_WIDTH_PX)
        self.assertAlmostEqual((bbox[2] - bbox[0]) / (bbox[3] - bbox[1]), 4.0, delta=0.02)

    def test_damaged_file_blocks_layout(self):
        path = self.root / "broken.png"
        path.write_bytes(b"not an image")
        item = analyze_print(path)
        result = pack_prints([item], BUILTIN_PRESETS[0])
        self.assertTrue(item.error)
        self.assertEqual(len(result.errors), 1)
        self.assertFalse(result.sheets)

    def test_jpeg_exif_orientation_is_applied(self):
        path = self.root / "rotated.jpg"
        image = Image.new("RGB", (100, 200), (10, 20, 30))
        exif = image.getexif()
        exif[274] = 6
        image.save(path, exif=exif)
        item = analyze_print(path)
        self.assertFalse(item.error)
        self.assertEqual(item.source_size, (200, 100))

    def test_mixed_layout_is_deterministic(self):
        transparent = analyze_print(self.transparent_print())
        full = analyze_print(self.full_print())
        items = [
            replace(transparent, path=f"{transparent.path}#a"),
            replace(full, path=f"{full.path}#b"),
            replace(transparent, path=f"{transparent.path}#c"),
            replace(full, path=f"{full.path}#d"),
        ]
        first = pack_prints(items, BUILTIN_PRESETS[0])
        second = pack_prints(list(reversed(items)), BUILTIN_PRESETS[0])
        signature = lambda result: [
            sorted((value.item.path, value.x, value.y, value.rotation) for value in sheet.placements)
            for sheet in result.sheets
        ]
        self.assertEqual(signature(first), signature(second))
        self.assertEqual(first.print_count, 4)

    def test_export_has_exact_canvas_dpi_and_transparency(self):
        item = analyze_print(self.transparent_print())
        result = pack_prints([item], BUILTIN_PRESETS[0])
        output = self.root / "output"
        files = export_layout(result, output)
        self.assertEqual([path.name for path in files], ["Автораскладка_001.png"])
        with Image.open(files[0]) as image:
            self.assertEqual(image.size, (BUILTIN_PRESETS[0].width_px, BUILTIN_PRESETS[0].height_px))
            self.assertEqual(image.mode, "RGBA")
            self.assertAlmostEqual(image.info["dpi"][0], 300, delta=0.1)
            self.assertEqual(image.getpixel((0, 0))[3], 0)

    def test_export_uses_validated_common_basename(self):
        item = analyze_print(self.transparent_print())
        result = pack_prints([item], BUILTIN_PRESETS[0])
        files = export_layout(result, self.root / "named", "Поставка.png")
        self.assertEqual(files[0].name, "Поставка_001.png")
        self.assertEqual(validate_output_basename("Поставка.png"), "Поставка")
        with self.assertRaises(ValueError):
            validate_output_basename("bad/name")

    def test_custom_presets_round_trip(self):
        store = MugLayoutPresetStore(self.root / "presets.json")
        created = store.create("Мой лист", 30.0, 40.0, 2.5)
        self.assertEqual(len(store.presets()), 5)
        updated = CanvasPreset(created.key, "Новый лист", 31.0, 41.0, 3.0)
        store.update(updated)
        self.assertEqual(store.custom_presets()[0].name, "Новый лист")
        store.delete(created.key)
        self.assertEqual(store.custom_presets(), [])


if __name__ == "__main__":
    unittest.main()
