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
    LayoutResult,
    LayoutSheet,
    Placement,
    PrintItem,
    analyze_print,
    export_layout,
    manual_placement_error,
    mm_to_px,
    move_placement,
    normalize_image,
    pack_prints,
    validate_output_basename,
)
from rex_workspace.mug_layout_settings import (
    BUILTIN_PRESETS,
    MugLayoutPreferences,
    MugLayoutPreferencesStore,
    MugLayoutPresetStore,
)


class MugLayoutEngineTests(unittest.TestCase):
    def test_manual_rotation_keeps_center_and_exports_alpha_within_bounds(self):
        preset = BUILTIN_PRESETS[0]
        path = self.root / "sparse.png"
        image = Image.new("RGBA", (PRINT_WIDTH_PX, PRINT_HEIGHT_PX))
        image.paste((255, 20, 30, 255), (200, 100, 250, 155))
        image.paste((255, 20, 30, 255), (1500, 840, 1600, 900))
        image.save(path)
        pose = Placement(analyze_print(path), 0, 1000, 0)
        center = pose.center
        margins = CanvasMargins(0.3, 0.6, 0.9, 0.5)
        result = LayoutResult(preset, (LayoutSheet((pose,)),), margins=margins)
        for angle in range(45, 361, 45):
            pose = pose.with_pose(pose.center, angle)
            self.assertEqual(pose.center, center)
            self.assertFalse(manual_placement_error(result, 0, pose))
            result = move_placement(result, 0, 0, pose)
            if angle == 45:
                with Image.open(export_layout(result, self.root / "manual")[0]) as output:
                    alpha = output.getchannel("A").getbbox()
                    self.assertEqual(output.size, (preset.width_px, preset.height_px))
                    self.assertAlmostEqual(output.info["dpi"][0], DPI, delta=.1)
                    self.assertTrue(all(abs(a - b) <= 2 for a, b in zip(alpha, pose.visible_bbox)))
        self.assertEqual(pose.rotation, 0)

    def test_manual_collision_uses_rotated_frames_and_allows_touching(self):
        preset = CanvasPreset("test", "Test", 40, 40)
        item = PrintItem("a", "a", content_bbox=(1100, 500, 1400, 600))
        first = Placement(item, 0, 0, 0)
        other = Placement(replace(item, path="b"), 0, PRINT_HEIGHT_PX, 0)
        result = LayoutResult(preset, (LayoutSheet((first, other)),))
        self.assertFalse(manual_placement_error(result, 0, first))
        rotated = first.with_pose(first.center, 45)
        self.assertIn("пересекаются", manual_placement_error(result, 0, rotated))
        self.assertIn("поля", manual_placement_error(result, 0, first.with_pose((0, 5), 45)))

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

    def test_transparent_a4_prints_follow_orientation_capacity_rules(self):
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
                for first_index, first in enumerate(sheet.placements):
                    for second in sheet.placements[first_index + 1:]:
                        l1, t1, r1, b1 = first.frame_rect
                        l2, t2, r2, b2 = second.frame_rect
                        gap_px = mm_to_px(result.gap_mm)
                        separated = r1 + gap_px <= l2 or r2 + gap_px <= l1 or b1 + gap_px <= t2 or b2 + gap_px <= t1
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

    def test_transparent_vertical_overhang_allows_three_frames_with_four_mm_gap(self):
        item = analyze_print(self.transparent_print())
        items = [replace(item, path=f"{item.path}#{index}", name=f"{index}.png") for index in range(3)]
        margins = CanvasMargins(0.3, 0.3, 0.3, 0.3)
        result = pack_prints(items, BUILTIN_PRESETS[0], margins, gap_mm=4.0)
        self.assertFalse(result.errors)
        self.assertEqual([len(sheet.placements) for sheet in result.sheets], [3])
        self.assertTrue(any(placement.frame_rect[1] < 0 or placement.frame_rect[3] > result.preset.height_px for placement in result.sheets[0].placements))
        safe = margins.content_rect(result.preset)
        for placement in result.sheets[0].placements:
            left, top, right, bottom = placement.visible_bbox
            self.assertGreaterEqual(left, safe[0])
            self.assertGreaterEqual(top, safe[1])
            self.assertLessEqual(right, safe[2])
            self.assertLessEqual(bottom, safe[3])

    def test_a3_sheets_never_contain_more_than_four_prints(self):
        cases = (
            (BUILTIN_PRESETS[2], (0, 1000, 100, 1100)),
            (BUILTIN_PRESETS[3], (2400, 0, 2500, 100)),
        )
        for preset, bbox in cases:
            item = PrintItem("tiny.png", "tiny.png", content_bbox=bbox)
            items = [replace(item, path=f"{preset.key}-tiny-{index}.png") for index in range(6)]
            result = pack_prints(items, preset, beam_width=512)
            self.assertFalse(result.errors)
            self.assertEqual(sum(len(sheet.placements) for sheet in result.sheets), len(items))
            self.assertTrue(all(len(sheet.placements) <= 4 for sheet in result.sheets))
            self.assertEqual(sorted(len(sheet.placements) for sheet in result.sheets), [2, 4])

    def test_custom_a3_size_uses_the_same_four_print_capacity(self):
        preset = CanvasPreset("custom-a3", "Custom A3", 42.0, 29.7)
        item = PrintItem("tiny.png", "tiny.png", content_bbox=(2400, 0, 2500, 100))
        items = [replace(item, path=f"custom-tiny-{index}.png") for index in range(5)]
        result = pack_prints(items, preset, beam_width=512)
        self.assertFalse(result.errors)
        self.assertEqual(sorted(len(sheet.placements) for sheet in result.sheets), [1, 4])

    def test_forced_solo_print_gets_its_own_sheet(self):
        items = [analyze_print(self.transparent_print(f"print-{index}.png")) for index in range(3)]
        result = pack_prints(items, BUILTIN_PRESETS[0], forced_solo_paths={items[1].path})
        self.assertEqual(len(result.sheets), 2)
        solo_sheets = [sheet for sheet in result.sheets if any(value.item.path == items[1].path for value in sheet.placements)]
        self.assertEqual(len(solo_sheets), 1)
        self.assertEqual(len(solo_sheets[0].placements), 1)
        placement = solo_sheets[0].placements[0]
        self.assertEqual(placement.rotation, 90)
        self.assertEqual(placement.visible_bbox[0], result.margins.left_px)

    def test_each_sheet_frame_group_is_centered_on_canvas_vertical_axis(self):
        item = analyze_print(self.full_print())
        items = [replace(item, path=f"{item.path}#{index}", name=f"{index}.jpg") for index in range(2)]
        result = pack_prints(items, BUILTIN_PRESETS[0])
        self.assertEqual(len(result.sheets), 1)
        sheet = result.sheets[0]
        left = min(placement.frame_rect[0] for placement in sheet.placements)
        right = max(placement.frame_rect[2] for placement in sheet.placements)
        self.assertLessEqual(abs(left + right - result.preset.width_px), 1)

    def test_matching_pair_is_pushed_to_opposite_canvas_sides_ignoring_gap(self):
        item = PrintItem("edge.png", "edge.png", content_bbox=(75, 100, 2475, 1046))
        items = [replace(item, path=f"edge-{index}.png", name=f"{index}.png") for index in range(2)]
        margins = CanvasMargins()
        portrait = pack_prints(items, BUILTIN_PRESETS[0], margins, gap_mm=50.0)
        landscape = pack_prints(items, BUILTIN_PRESETS[1], margins, gap_mm=50.0)

        self.assertEqual([len(sheet.placements) for sheet in portrait.sheets], [2])
        portrait_placements = sorted(portrait.sheets[0].placements, key=lambda value: value.x)
        self.assertTrue(all(value.rotation == 90 for value in portrait_placements))
        self.assertEqual(portrait_placements[0].frame_rect[0], 0)
        self.assertEqual(portrait_placements[1].frame_rect[2], portrait.preset.width_px)
        self.assertGreaterEqual(portrait_placements[0].visible_bbox[0], margins.left_px)
        self.assertLessEqual(portrait_placements[1].visible_bbox[2], portrait.preset.width_px - margins.right_px)
        portrait_y = round((portrait.preset.height_px - portrait_placements[0].frame_size[1]) / 2)
        self.assertEqual([value.y for value in portrait_placements], [portrait_y, portrait_y])
        self.assertLess(
            portrait_placements[1].frame_rect[0] - portrait_placements[0].frame_rect[2],
            mm_to_px(portrait.gap_mm),
        )

        self.assertEqual([len(sheet.placements) for sheet in landscape.sheets], [2])
        landscape_placements = sorted(landscape.sheets[0].placements, key=lambda value: value.y)
        self.assertTrue(all(value.rotation == 0 for value in landscape_placements))
        self.assertEqual(landscape_placements[0].frame_rect[1], 0)
        self.assertEqual(landscape_placements[1].frame_rect[3], landscape.preset.height_px)
        self.assertGreaterEqual(landscape_placements[0].visible_bbox[1], margins.top_px)
        self.assertLessEqual(landscape_placements[1].visible_bbox[3], landscape.preset.height_px - margins.bottom_px)
        landscape_x = round((landscape.preset.width_px - landscape_placements[0].frame_size[0]) / 2)
        self.assertEqual([value.x for value in landscape_placements], [landscape_x, landscape_x])
        self.assertLess(
            landscape_placements[1].frame_rect[1] - landscape_placements[0].frame_rect[3],
            mm_to_px(landscape.gap_mm),
        )

    def test_matching_pair_axis_center_is_clamped_by_visible_margins(self):
        item = PrintItem("full.png", "full.png", content_bbox=(0, 0, PRINT_WIDTH_PX, PRINT_HEIGHT_PX))
        items = [replace(item, path=f"full-{index}.png") for index in range(2)]

        portrait_margins = CanvasMargins(top_cm=5.0)
        portrait = pack_prints(items, BUILTIN_PRESETS[0], portrait_margins)
        portrait_placements = portrait.sheets[0].placements
        self.assertEqual(len({value.y for value in portrait_placements}), 1)
        self.assertEqual(portrait_placements[0].y, portrait_margins.top_px)

        landscape_margins = CanvasMargins(left_cm=5.0)
        landscape = pack_prints(items, BUILTIN_PRESETS[1], landscape_margins)
        landscape_placements = landscape.sheets[0].placements
        self.assertEqual(len({value.x for value in landscape_placements}), 1)
        self.assertEqual(landscape_placements[0].x, landscape_margins.left_px)

        for result in (portrait, landscape):
            safe = result.margins.content_rect(result.preset)
            for placement in result.sheets[0].placements:
                left, top, right, bottom = placement.visible_bbox
                self.assertGreaterEqual(left, safe[0])
                self.assertGreaterEqual(top, safe[1])
                self.assertLessEqual(right, safe[2])
                self.assertLessEqual(bottom, safe[3])

    def test_portrait_sheet_never_mixes_two_horizontal_with_vertical_print(self):
        preset = CanvasPreset("tall", "Tall", 21.0, 50.0)
        horizontal = PrintItem("horizontal.png", "horizontal.png", content_bbox=(297, 105, 2253, 1041))
        vertical_only = PrintItem("vertical.png", "vertical.png", content_bbox=(0, 0, PRINT_WIDTH_PX, PRINT_HEIGHT_PX))
        items = [
            replace(horizontal, path="horizontal-1.png"),
            replace(horizontal, path="horizontal-2.png"),
            vertical_only,
        ]
        result = pack_prints(items, preset)
        self.assertFalse(result.errors)
        for sheet in result.sheets:
            rotations = [placement.rotation for placement in sheet.placements]
            self.assertFalse(rotations.count(0) >= 2 and 90 in rotations)

    def test_portrait_sheet_with_two_vertical_prints_is_closed_for_third(self):
        vertical_only = PrintItem("vertical.png", "vertical.png", content_bbox=(0, 0, PRINT_WIDTH_PX, PRINT_HEIGHT_PX))
        tiny = PrintItem("tiny.png", "tiny.png", content_bbox=(1220, 540, 1320, 640))
        items = [
            replace(vertical_only, path="vertical-1.png"),
            replace(vertical_only, path="vertical-2.png"),
            tiny,
        ]
        result = pack_prints(items, BUILTIN_PRESETS[0])
        self.assertFalse(result.errors)
        self.assertEqual(sorted(len(sheet.placements) for sheet in result.sheets), [1, 2])
        for sheet in result.sheets:
            rotations = [placement.rotation for placement in sheet.placements]
            if rotations.count(90) >= 2:
                self.assertEqual(len(rotations), 2)

    def test_landscape_sheet_with_two_horizontal_prints_is_closed_for_third(self):
        horizontal = PrintItem("horizontal.png", "horizontal.png", content_bbox=(0, 0, PRINT_WIDTH_PX, PRINT_HEIGHT_PX))
        tiny = PrintItem("tiny.png", "tiny.png", content_bbox=(1220, 540, 1320, 640))
        items = [
            replace(horizontal, path="horizontal-1.png"),
            replace(horizontal, path="horizontal-2.png"),
            tiny,
        ]
        result = pack_prints(items, BUILTIN_PRESETS[1])
        self.assertFalse(result.errors)
        self.assertEqual(sorted(len(sheet.placements) for sheet in result.sheets), [1, 2])
        for sheet in result.sheets:
            rotations = [placement.rotation for placement in sheet.placements]
            if rotations.count(0) >= 2:
                self.assertEqual(len(rotations), 2)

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
        created = store.create("Мой лист", 30.0, 40.0)
        self.assertEqual(len(store.presets()), 5)
        updated = CanvasPreset(created.key, "Новый лист", 31.0, 41.0)
        store.update(updated)
        self.assertEqual(store.custom_presets()[0].name, "Новый лист")
        store.delete(created.key)
        self.assertEqual(store.custom_presets(), [])

    def test_legacy_preset_gap_is_ignored_and_preferences_round_trip(self):
        presets_path = self.root / "presets.json"
        presets_path.write_text(
            '[{"key":"legacy","name":"Старый","width_cm":30,"height_cm":40,"gap_mm":7}]',
            encoding="utf-8",
        )
        preset = MugLayoutPresetStore(presets_path).custom_presets()[0]
        self.assertEqual((preset.width_cm, preset.height_cm), (30.0, 40.0))
        self.assertFalse(hasattr(preset, "gap_mm"))

        preferences_store = MugLayoutPreferencesStore(self.root / "settings.json")
        expected = MugLayoutPreferences("legacy", 4.0, CanvasMargins(0.3, 0.4, 0.5, 0.6), str(self.root))
        preferences_store.save(expected)
        self.assertEqual(preferences_store.load(), expected)


if __name__ == "__main__":
    unittest.main()
