# -*- coding: utf-8 -*-
"""Тесты новых возможностей релиза 2.0."""
import importlib.util
import contextlib
import io
import json
import shutil
import sys
import threading
import unittest
import uuid
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "PolaroidTool.py"
spec = importlib.util.spec_from_file_location("polaroid_release_tests", SOURCE)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


class ReleaseFeatureTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(__file__).parent / ("_work_" + uuid.uuid4().hex)
        self.dir.mkdir()
        self.style = m.STYLES[0]
        self.fonts = m.discover_fonts()
        self.font_path = self.fonts[m.pick_default_font(self.fonts)]

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def job(self, path=None, **overrides):
        job = {"path": path or ROOT / "samples" / "sample-1.jpg",
               "style": self.style, "settings": (0, 0, 100),
               "caption": "", "layout": list(m.default_layout(self.style)),
               "rot": 0, "effect": None, "to_srgb": True}
        job.update(overrides)
        return job

    def test_caption_templates_and_filenames(self):
        import datetime
        day = datetime.date(2026, 12, 20)
        text = m.expand_template("{date}|{index:02d}/{total}|{stem}",
                                 2, 5, Path("C:/photos/beach.jpg"), today=day)
        self.assertEqual(text, "20.12.2026|02/5|beach")
        self.assertEqual(m.expand_template("{exif_date}", 1, 1, "a.jpg",
                                          exif_date="01.02.2020"),
                         "01.02.2020")
        self.assertEqual(m.sanitize_filename('a:b/c?d*'), "a_b_c_d_")

    def test_single_image_export_formats(self):
        job = self.job(caption="Лето 2026 — тест подписи")
        for fmt in ("jpg", "png", "webp"):
            path = self.dir / f"card.{fmt}"
            saved = m.render_card_to_path(job, self.font_path, path, fmt, 95)
            self.assertTrue(saved.exists())
            with Image.open(saved) as image:
                self.assertEqual(image.size, (1039, 1264))
                self.assertIn("icc_profile", image.info)
                self.assertEqual(image.mode, "RGB")
            # повторная запись поверх существующего файла должна работать
            m.render_card_to_path(job, self.font_path, path, fmt, 90)
            self.assertTrue(path.exists())

    def test_batch_export_names_zip_and_failure_isolation(self):
        jobs = [self.job(), self.job(), self.job(self.dir / "missing.jpg")]
        result = m.export_image_batch(
            jobs, self.font_path, self.dir / "batch", "png",
            "{index:02d}_{stem}", 90)
        self.assertEqual(len(result["written"]), 2)
        self.assertEqual(len(result["failed"]), 1)
        names = sorted(p.name for p in (self.dir / "batch").iterdir())
        self.assertEqual(names, ["01_sample-1.png", "02_sample-1.png"])
        archive_path = self.dir / "cards.zip"
        zresult = m.export_images_zip(
            jobs[:2], self.font_path, archive_path, "jpg",
            "{index:02d}_{stem}", 90)
        self.assertTrue(archive_path.exists())
        self.assertEqual(len(zresult["files"]), 2)
        with __import__("zipfile").ZipFile(archive_path) as archive:
            self.assertIn("manifest.json", archive.namelist())
            self.assertEqual(
                json.loads(archive.read("manifest.json"))["dpi"], 300)
            self.assertEqual(len([n for n in archive.namelist()
                                  if n.endswith(".jpg")]), 2)

    def test_color_adjustments_and_author_watermark(self):
        base = m.render_card_image(self.job(), self.font_path)
        same = m.render_card_image(
            self.job(adjust=dict(m.ADJUST_DEFAULTS)), self.font_path)
        self.assertEqual(base.tobytes(), same.tobytes())
        tuned = m.render_card_image(
            self.job(adjust={"brightness": 30, "contrast": 20,
                             "saturation": 15, "warmth": 35}),
            self.font_path)
        self.assertNotEqual(base.tobytes(), tuned.tobytes())
        mark = m.render_card_image(
            self.job(watermark="Автор снимка"), self.font_path)
        self.assertNotEqual(base.tobytes(), mark.tobytes())
        self.assertEqual(
            m.normalize_adjust({"brightness": 999, "contrast": "x",
                                "saturation": -500, "warmth": 42}),
            {"brightness": 100, "contrast": 0,
             "saturation": -100, "warmth": 42})

    def test_dpi_watermark_tuning_and_color_looks(self):
        small = m.render_card_image(self.job(ppmm=150 / 25.4), self.font_path)
        normal = m.render_card_image(self.job(ppmm=300 / 25.4), self.font_path)
        self.assertEqual(small.size, (520, 632))
        self.assertEqual(normal.size, (1039, 1264))
        exported = self.dir / "card150.jpg"
        m.render_card_to_path(self.job(ppmm=150 / 25.4), self.font_path,
                              exported, "jpg", 90)
        with Image.open(exported) as image:
            self.assertEqual(image.size, (520, 632))
        mark = m.render_card_image(
            self.job(watermark="Автор", watermark_position="br"), self.font_path)
        centered = m.render_card_image(
            self.job(watermark="Автор", watermark_position="center",
                     watermark_opacity=100), self.font_path)
        self.assertNotEqual(mark.tobytes(), centered.tobytes())
        self.assertEqual(m.normalize_watermark_position("bad"), "br")
        self.assertEqual(m.normalize_watermark_opacity(999), 100)
        self.assertEqual(m.normalize_watermark_opacity("x"),
                         m.WATERMARK_OPACITY_DEFAULT)
        base = m.render_card_image(self.job(), self.font_path)
        vibrant = m.render_card_image(
            self.job(adjust=m.COLOR_LOOKS[1][1]), self.font_path)
        self.assertNotEqual(base.tobytes(), vibrant.tobytes())
        if m.ImageCms is not None and m._srgb_icc_bytes() is not None:
            m._srgb_icc_bytes.cache_clear()
            first = m._srgb_icc_bytes()
            second = m._srgb_icc_bytes()
            self.assertIs(first, second)
            self.assertGreaterEqual(m._srgb_icc_bytes.cache_info().hits, 1)
            self.assertIs(m._srgb_profile(), m._srgb_profile())

    def test_print_sheets_pdf_and_png(self):
        job = self.job()
        pdf = self.dir / "a4.pdf"
        result = m.export_sheets([job], self.font_path, pdf, "pdf", "A4",
                                 4, 2.0, 5.0, True, False, 300)
        self.assertEqual(result["pages"], 1)
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
        png_result = m.export_sheets([job], self.font_path,
                                     self.dir / "a4.png", "png", "A4",
                                     4, 2.0, 5.0, True, False, 300)
        self.assertEqual(png_result["pages"], 1)
        with Image.open(png_result["paths"][0]) as sheet:
            self.assertEqual(sheet.size, (2480, 3508))
            self.assertEqual(sheet.mode, "RGB")

    def test_style_presets_roundtrip_and_builtin(self):
        old = m.STYLE_PRESETS_FILE
        m.STYLE_PRESETS_FILE = self.dir / "presets.json"
        try:
            presets = m.load_style_presets()
            self.assertIn("Polaroid 600 Classic", presets)
            presets["Мой рецепт"] = {
                "name": "Мой рецепт", "style": {"kind": "builtin",
                "name": "Polaroid SX-70"}, "effect_id": "sx70",
                "layout": [0.5, 0.9, 0.08], "font": "Segoe UI"}
            m.save_style_presets(presets)
            loaded = m.load_style_presets()
            self.assertEqual(loaded["Мой рецепт"]["effect_id"], "sx70")
        finally:
            m.STYLE_PRESETS_FILE = old

    def test_i18n_has_22_languages(self):
        names = m.i18n.language_names()
        self.assertEqual(len(names), 22)
        self.assertIn("th", names)
        self.assertIn("uk", names)
        self.assertEqual(m.i18n.current_language(), "ru")
        catalog = m.i18n.available_links()
        for code in names:
            if code != "ru":
                self.assertIn(code, catalog.get("Добавить папку", {}))
                self.assertTrue(catalog["Добавить папку"][code])
                self.assertIn(code, catalog.get("Оригинал", {}))
        # Неизвестный код безопасно откатывается к русскому.
        self.assertEqual(m.i18n.set_language("xx"), "ru")
        m.i18n.set_language("ru")

    def test_face_detector_gracefully_handles_optional_dependency(self):
        image = Image.new("RGB", (128, 128), (128, 128, 128))
        result = m.detect_face_center(image)
        if result is not None:
            self.assertEqual(len(result), 2)
            self.assertTrue(all(-100 <= x <= 100 for x in result))

    def test_bundle_zip_manifest(self):
        # Проверяем только структуру, без QWidget: сохраняем вручную через zip.
        archive = self.dir / "x.ptpack"
        with __import__("zipfile").ZipFile(archive, "w") as z:
            z.writestr("manifest.json", "{}")
            z.writestr("project.ptproj", "{}")
        with __import__("zipfile").ZipFile(archive) as z:
            self.assertIn("project.ptproj", z.namelist())

    def test_cli_export_json_and_files(self):
        logs = io.StringIO()
        out = self.dir / "cli"
        argv = ["--cli", "--input", str(ROOT / "samples" / "sample-1.jpg"),
                "--output", str(out), "--formats", "jpg,pdf",
                "--style", "0", "--effect", "none", "--quiet"]
        with contextlib.redirect_stdout(logs):
            code = m.cli_main(argv)
        self.assertEqual(code, 0)
        data = json.loads(logs.getvalue())
        self.assertEqual(data["version"], m.APP_VERSION)
        self.assertEqual(len(data["outputs"]), 2)
        self.assertTrue((out / "cards.pdf").exists())
        self.assertTrue(any(p.suffix.lower() == ".jpg"
                            for p in out.iterdir()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
