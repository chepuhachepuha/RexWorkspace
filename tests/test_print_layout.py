import math
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fitz
import numpy as np
from PIL import Image, ImageDraw, TiffImagePlugin
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from rex_workspace.app import PrintLayoutPage, create_application
from rex_workspace.workflow import WorkflowRepository
from rex_workspace.workflow_service import WorkflowCoordinator
from rex_workspace.workspace_settings import WorkspaceSettings
from rex_workspace.mug_layout_engine import CanvasMargins, CanvasPreset
from rex_workspace.mug_layout_settings import MugLayoutPresetStore
from rex_workspace.print_layout import PrintCanvas, PrintPreferencesStore
from rex_workspace.print_layout_engine import (
    _exclusion, _open_pages, _overlaps, export_layout, pack_prints, render_sheet,
)


ZERO = CanvasMargins(0, 0, 0, 0)


def cm(pixels):
    return pixels * 2.54 / 300


def sheet(w, h):
    return CanvasPreset("test", "Тест", cm(w), cm(h))


class PrintLayoutTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def png(self, name, size, color="red", dpi=72):
        path = self.root / name
        Image.new("RGBA", size, color).save(path, dpi=(dpi, dpi))
        return path

    def cmyk_alpha_tiff(self, name, alpha):
        # Match the five-channel TIFFs from production, including ExtraSamples=2.
        height, width = alpha.shape
        data = np.empty((height, width, 5), dtype=np.uint8)
        data[:, :, :4] = (12, 93, 120, 10)
        data[:, :, 4] = alpha
        header = TiffImagePlugin.ImageFileDirectory_v2()
        for key, value in {
            256: width, 257: height, 258: (8,)*5, 259: 1, 262: 5, 273: (0,),
            277: 5, 278: height, 279: (data.nbytes,), 282: 72, 283: 72, 296: 2, 338: (2,),
        }.items():
            header[key] = value
        path = self.root / name
        with path.open("wb") as stream:
            header.save(stream)
            stream.write(data.tobytes())
        return path

    def test_five_channel_tiffs_preserve_alpha_in_all_exports(self):
        alpha = np.zeros((100, 180), np.uint8)
        alpha[5:95, 10:170] = 255
        alpha[5, 10:170] = np.arange(1, 161)
        alpha[25:75, 60:120] = 0
        opaque = np.full_like(alpha, 255)
        paths = [self.cmyk_alpha_tiff("Принт [4T].tif", alpha),
                 self.cmyk_alpha_tiff("Принт [5T].TIFF", opaque)]
        for path, expected in zip(paths, (alpha, opaque)):
            with _open_pages(path) as (count, read):
                self.assertEqual(count, 1)
                np.testing.assert_array_equal(np.asarray(read(0).getchannel("A")), expected)
        paths.append(self.png("another.png", (60, 40)))
        result = pack_prints(paths, sheet(500, 400), ZERO, 2)
        self.assertFalse(result.errors)
        self.assertEqual(result.print_count, 3)
        self.assertEqual(len(result.sheets), 1)
        expected = np.zeros((400, 500), np.uint8)
        for p in result.sheets[0].placements:
            self.assertEqual(p.rotation % 90, 0)
            mask = {paths[0]: alpha[5:95, 10:170], paths[1]: opaque,
                    paths[2]: np.full((40, 60), 255, np.uint8)}[Path(p.item.path)]
            expected[p.y:p.y+p.height, p.x:p.x+p.width] = np.rot90(mask, int(p.rotation//90))
        expected = expected[:np.nonzero(expected)[0].max()+1]
        for fmt in ("PNG", "TIFF", "PDF"):
            target, = export_layout(result, self.root, "test", fmt)
            if fmt == "PDF":
                with fitz.open(target) as doc:
                    mask = fitz.Pixmap(doc, doc[0].get_images()[0][1])
                    saved = np.frombuffer(mask.samples, np.uint8).reshape(mask.height, mask.width)
            else:
                with Image.open(target) as image:
                    saved = np.asarray(image.getchannel("A"))
            np.testing.assert_array_equal(saved, expected)

    def test_mixed_raster_extensions_preserve_opaque_background(self):
        paths = []
        for ext in (".JPEG", ".jpg", ".bmp", ".webp"):
            path = self.root / ("print" + ext)
            Image.new("RGB", (60, 40), "white").save(path)
            paths.append(path)
            self.assertIn(ext.lower(), PrintLayoutPage.EXTENSIONS)
        result = pack_prints(paths, sheet(360, 300), ZERO)
        self.assertFalse(result.errors)
        self.assertEqual(result.print_count, 4)
        for page in result.sheets:
            for p in page.placements:
                self.assertEqual(p.item.content_bbox, (0, 0, 60, 40))

    def test_trim_outer_transparency_keep_scale_ignore_dpi(self):
        path = self.root / "p.png"
        im = Image.new("RGBA", (500, 600))
        im.paste((80, 90, 100, 255), (10, 12, 110, 72))
        im.putpixel((110, 71), (100, 20, 30, 1))
        im.save(path, dpi=(72, 72))
        result = pack_prints([path], sheet(200, 140), ZERO, 0, cm(101), cm(60))
        self.assertFalse(result.errors)
        pos = result.sheets[0].placements[0]
        self.assertEqual((pos.width, pos.height), (101, 60))
        self.assertEqual(render_sheet(result.sheets[0], result.preset).getpixel((100, 59))[3], 1)
        self.assertTrue(pack_prints([path], sheet(200, 140), ZERO, 0, cm(100), cm(60)).errors)

    def test_mixed_folder_and_file_picker_export_all_pdf_and_tiff_pages(self):
        app = create_application([])
        folder = self.root / "art"
        nested = folder / "nested"
        nested.mkdir(parents=True)
        self.png("art/sample.png", (40, 30))
        Image.new("RGB", (35, 30), "yellow").save(folder / "single.TIF")
        frames = []
        for color in ("green", "purple"):
            frame = Image.new("RGBA", (300, 160))
            frame.paste(color, (40, 20, 140, 70))
            frames.append(frame)
        tiff = nested / "layers.TiFf"
        frames[0].save(tiff, save_all=True, append_images=frames[1:], dpi=(72, 72))
        pdf = folder / "pages.PDF"
        with fitz.open() as doc:
            for color in ((1, 0, 0), (0, 0, 1)):
                page = doc.new_page(width=72, height=72)
                page.draw_rect(fitz.Rect(12, 12, 60, 48), color=None, fill=color)
            doc.save(pdf)
        page = PrintLayoutPage(MugLayoutPresetStore(self.root / "presets.json"),
                               preferences_store=PrintPreferencesStore(self.root / "settings.json"))
        self.addCleanup(page.close)
        self.assertEqual(page.add_paths([folder]), 4)
        self.wait_for(page.export_button.isEnabled)
        self.assertEqual(page.print_list.count(), 4)
        self.assertEqual(page.result.print_count, 6)
        self.assertIn("принтов: 6", page.summary.text())
        self.assertIn("принтов: 6", page.group_list.item(0).text())
        expected = {
            (pdf.name, 0): ((300, 300), (50, 50, 250, 200), (255, 0, 0)),
            (pdf.name, 1): ((300, 300), (50, 50, 250, 200), (0, 0, 255)),
            (tiff.name, 0): ((300, 160), (40, 20, 140, 70), (0, 128, 0)),
            (tiff.name, 1): ((300, 160), (40, 20, 140, 70), (128, 0, 128)),
        }
        paths = export_layout(page.result, self.root, "mixed")
        for sheet_result, output in zip(page.result.sheets, paths):
            with Image.open(output) as image:
                for pos in sheet_result.placements:
                    key = Path(pos.item.path).name, pos.item.page_index
                    if key[0] in (pdf.name, tiff.name):
                        size, bbox, color = expected.pop(key)
                        self.assertEqual(pos.item.source_size, size)
                        self.assertEqual(pos.item.content_bbox, bbox)
                        self.assertEqual(image.getpixel((pos.x+pos.width//2, pos.y+pos.height//2))[:3], color)
        self.assertFalse(expected)
        page.clear()
        with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(tiff), str(pdf)], "")) as picker:
            page.choose_files()
        for extension in ("*.tif", "*.tiff", "*.pdf"):
            self.assertIn(extension, picker.call_args.args[-1].split("(", 1)[1].split())
        self.wait_for(page.export_button.isEnabled)
        self.assertEqual(page.result.print_count, 4)

    def test_unreadable_tiff_and_blank_or_protected_pdf_block_export(self):
        broken = self.root / "broken.tiff"
        broken.write_bytes(b"bad")
        blank = self.root / "blank.pdf"
        locked = self.root / "locked.pdf"
        with fitz.open() as doc:
            page = doc.new_page(width=72, height=72)
            page.draw_rect(fitz.Rect(12, 12, 60, 48), fill=(0, 0, 0))
            doc.new_page(width=72, height=72)
            doc.save(blank)
            doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="test")
        result = pack_prints([broken, blank, locked], sheet(400, 400), ZERO)
        self.assertEqual(result.print_count, 1)
        self.assertEqual(len(result.errors), 3)
        self.assertIn("Стр. 2", result.errors[1].error)
        self.assertIn("паролем", result.errors[2].error)
        with self.assertRaises(ValueError):
            export_layout(result, self.root, "test")

    def test_rotation_with_narrow_feasible_interval(self):
        # Long rectangle fits at about 37 degrees, but not at any multiple of 15.
        path = self.png("angle.png", (2200, 400))
        res = pack_prints([path], sheet(2002, 1643), ZERO, 0, cm(2002), cm(1643))
        self.assertFalse(res.errors)
        p = res.sheets[0].placements[0]
        self.assertNotAlmostEqual(p.rotation % 15, 0)
        self.assertLessEqual(p.width, 2002)
        self.assertLessEqual(p.height, 1643)
        self.assertEqual(render_sheet(res.sheets[0], res.preset).getbbox(), (0, 0, p.width, p.height))

    def test_closed_holes_reserved_even_with_zero_gap(self):
        ring = self.root / "ring.png"
        image = Image.new("RGBA", (300, 300))
        ImageDraw.Draw(image).rectangle((0, 0, 299, 299), outline="blue", width=20)
        image.save(ring)
        inner = self.png("inner.png", (90, 90), (255, 0, 0, 1))
        for gap in (0, 2):
            res = pack_prints([inner, ring], sheet(300, 300), ZERO, gap)
            self.assertFalse(res.errors)
            self.assertEqual(len(res.sheets), 2)
            self.assertEqual(res.print_count, 2)
            self.assertEqual(render_sheet(res.sheets[0], res.preset).getpixel((150, 150))[3], 0)

    def test_open_recess_can_still_hold_another_print(self):
        path = self.root / "open.png"
        image = Image.new("RGBA", (300, 300))
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 299, 299), outline="blue", width=20)
        draw.rectangle((80, 0, 219, 25), fill=(0, 0, 0, 0))
        image.save(path)
        second = self.png("other.png", (90, 90))
        res = pack_prints([path, second], sheet(300, 300), ZERO, 1)
        self.assertEqual(res.print_count, 2)
        self.assertEqual(len(res.sheets), 1)

    def test_white_ring_black_outline_only_on_preview(self):
        app = create_application([])
        path = self.root / "white.png"
        ring = Image.new("RGBA", (200, 200))
        ImageDraw.Draw(ring).ellipse((0, 0, 199, 199), outline="white", width=30)
        ring.save(path)
        res = pack_prints([path], sheet(300, 300), CanvasMargins(*([cm(50)]*4)), 0)
        canvas = PrintCanvas()
        self.addCleanup(canvas.close)
        canvas.set_result(res, "test", 0)
        app.processEvents()
        image = QImage(300, 300, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        rect = QRectF(0, 0, 300, 300)
        canvas.scene().render(painter, rect, rect)
        painter.end()
        # Neither the paper guide nor a bounding rectangle follows the inner circle.
        self.assertTrue(any(image.pixelColor(x, 150).lightness() < 50 for x in range(77, 84)))
        self.assertTrue(any(image.pixelColor(x, 90).lightness() < 50 for x in range(64, 76)))
        self.assertEqual(image.pixelColor(150, 150).lightness(), 255)
        saved = export_layout(res, self.root, "white-ring")[0]
        with Image.open(saved) as output:
            rgba = np.asarray(output)
            self.assertTrue((rgba[rgba[:, :, 3] > 0, :3] == 255).all())
            self.assertEqual(output.getpixel((150, 150))[3], 0)

    def test_diagonal_clearance_measured_from_pixel_edges(self):
        one = np.ones((1, 1), np.uint8)
        for gap in [0, 1, 2.5, 5]:
            pad = math.ceil(gap)
            obstacle = [(-pad, -pad, _exclusion(one, gap))]
            for x in range(7):
                for y in range(7):
                    distance = math.hypot(max(0, x-1), max(0, y-1))
                    self.assertEqual(_overlaps(one, x, y, obstacle), (x == y == 0) or distance < gap)

    def test_empty_invalid_oversize_and_modified_files_block_export(self):
        empty = self.png("empty.png", (10, 10), None)
        bad = self.root / "broken.png"
        bad.write_bytes(b"bad")
        large = self.png("large.png", (350, 250))
        ok = self.png("ok.png", (100, 80))
        res = pack_prints([ok, empty, bad, large], sheet(200, 200), ZERO)
        self.assertEqual(len(res.errors), 3)
        self.assertEqual(res.print_count, 1)
        with self.assertRaises(ValueError):
            export_layout(res, self.root / "out", "test")
        self.assertFalse((self.root / "out").exists())
        res = pack_prints([ok], sheet(200, 200), ZERO)
        self.png("ok.png", (99, 90))
        with self.assertRaisesRegex(ValueError, "изменился"):
            export_layout(res, self.root, "test")
        self.assertIsNone(pack_prints([ok], sheet(200, 200), ZERO, cancelled=lambda: True))
        with self.assertRaisesRegex(ValueError, "поля"):
            pack_prints([ok], sheet(100, 100), CanvasMargins(1, 1, 1, 1))

    def test_separate_files_all_formats_dimensions_alpha_and_margins(self):
        files = [self.png(f"{i}.png", (140, 120), (100, 80, 60, 128)) for i in range(3)]
        margins = CanvasMargins(cm(11), cm(13), cm(15), cm(17))
        res = pack_prints(files, sheet(166, 150), margins)
        self.assertEqual(len(res.sheets), 3)
        self.assertCountEqual([p.item.path for s in res.sheets for p in s.placements], list(map(str, files)))
        for fmt in ("PNG", "TIFF", "PDF"):
            outputs = export_layout(res, self.root, "Batch", fmt)
            self.assertEqual([p.name for p in outputs], [f"Batch_{i:03d}_w_0.01m_h_0.01m.{fmt.lower()}" for i in (1, 2, 3)])
            for path in outputs:
                if fmt == "PDF":
                    with fitz.open(path) as doc:
                        self.assertEqual(len(doc), 1)
                        page = doc[0]
                        self.assertAlmostEqual(page.rect.width, 166*72/300, places=4)
                        self.assertAlmostEqual(page.rect.height, 150*72/300, places=4)
                        self.assertEqual(page.get_images()[0][2:4], (166, 150))
                else:
                    with Image.open(path) as im:
                        self.assertEqual(im.size, (166, 150))
                        self.assertEqual(im.getbbox(), (11, 13, 151, 133))
                        self.assertEqual(im.getpixel((70, 70))[3], 128)
                        self.assertAlmostEqual(im.info["dpi"][0], 300, places=2)

    def test_bottom_trim_per_sheet_in_preview_and_all_exports(self):
        app = create_application([])
        files = [self.png("first.png", (500, 450)), self.png("second.png", (500, 360))]
        margins = CanvasMargins(cm(11), cm(13), cm(15), cm(17))
        result = pack_prints(files, sheet(600, 800), margins)
        self.assertEqual([s.height_px for s in result.sheets], [480, 390])
        canvas = PrintCanvas()
        self.addCleanup(canvas.close)
        canvas.set_result(result, "trim", 0)
        app.processEvents()
        self.assertEqual([p.rect().height() for p in canvas.pages], [480, 390])
        self.assertEqual(result.preset.height_px, 800)
        for fmt in ("PNG", "TIFF", "PDF"):
            outputs = export_layout(result, self.root, "Партия", fmt)
            self.assertEqual([p.name for p in outputs], [
                f"Партия_001_w_0.05m_h_0.04m.{fmt.lower()}",
                f"Партия_002_w_0.05m_h_0.03m.{fmt.lower()}",
            ])
            for path, height in zip(outputs, (480, 390)):
                if fmt == "PDF":
                    with fitz.open(path) as doc:
                        self.assertAlmostEqual(doc[0].rect.height, height*72/300, places=4)
                        self.assertEqual(doc[0].get_images()[0][2:4], (600, height))
                else:
                    with Image.open(path) as im:
                        self.assertEqual(im.size, (600, height))
                        self.assertEqual(im.getbbox(), (11, 13, 511, height-17))
        example = replace(result, preset=CanvasPreset("roll", "Рулон", 57, 200),
                          sheets=(replace(result.sheets[0], height_px=round(192*300/2.54)),))
        self.assertEqual(example.export_filenames("Принты", "PNG"), ["Принты_001_w_0.57m_h_1.92m.png"])

    def test_live_settings_separate_groups_read_only_preview_and_export(self):
        app = create_application([])
        store = PrintPreferencesStore(self.root / "settings.json")
        presets = MugLayoutPresetStore(self.root / "presets.json")
        preset = presets.create("Тест", 5, 5)
        workflow = WorkflowCoordinator(WorkflowRepository(self.root / "workflow.db"), WorkspaceSettings(str(self.root)))
        store.save(replace(store.load(), output_path=str(self.root / "old")))
        page = PrintLayoutPage(presets, preferences_store=store, workflow=workflow)
        self.addCleanup(page.close)
        page.resize(984, 680)
        page.show()
        app.processEvents()
        page.reload_presets(preset.key)
        for folder in ("A", "B"):
            (self.root / folder).mkdir()
            self.png(f"{folder}/art.png", (200, 200))
        self.assertEqual(page.add_paths([self.root / "A", self.root / "B"]), 2)
        self.assertFalse(page.rotation_buttons)
        page.canvas_settings.max_width.setValue(1)
        page.canvas_settings.max_height.setValue(1)
        self.wait_for(lambda: all(g.result for g in page.groups))
        self.assertFalse(page.export_button.isEnabled())
        self.assertTrue(page.result.errors)
        page.canvas_settings.max_width.setValue(3)
        page.canvas_settings.max_height.setValue(3)
        page.export_format.setCurrentText("PDF")
        self.wait_for(page.export_button.isEnabled)
        self.assertEqual([g.result.print_count for g in page.groups], [1, 1])
        self.assertEqual(len(page.canvas.pages), 1)
        self.assertEqual(len(page.canvas.prints), 0)
        QTest.mouseClick(page.tiles_view_button, Qt.MouseButton.LeftButton)
        self.assertEqual(page.canvas.mode, "tiles")
        self.assertEqual(store.load().max_width_cm, 3)
        self.assertEqual(store.load().output_format, "PDF")
        self.assertEqual(store.load().preset_key, preset.key)
        output = workflow.settings.working_root / "!РУЧНАЯ"
        self.assertEqual(Path(page.output_path.text()), output)
        self.assertFalse(page.choose_output_button.isVisible())
        with patch.object(QMessageBox, "information") as success:
            QTest.mouseClick(page.export_button, Qt.MouseButton.LeftButton)
            self.wait_for(lambda: success.called)
        self.assertEqual(len(list(output.glob("*.pdf"))), 2)
        self.assertFalse(any(p.is_dir() for p in output.iterdir()))
        self.assertFalse((self.root / "old").exists())
        self.assertTrue(page.export_button.isEnabled())

        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm:
            QTest.mouseClick(page.export_button, Qt.MouseButton.LeftButton)
            confirm.assert_called_once()
        self.assertTrue(page.export_button.isEnabled())
        page.base_name.setText(page.groups[0].base_name)
        with patch.object(QMessageBox, "warning") as warning:
            QTest.mouseClick(page.export_button, Qt.MouseButton.LeftButton)
            self.assertIn("Совпадают имена", warning.call_args.args[-1])

    def wait_for(self, check):
        deadline = time.monotonic() + 10
        while not check() and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(.005)
        self.assertTrue(check())
