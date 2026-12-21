# -*- coding: utf-8 -*-
"""Автотесты исправленной версии. Запуск: python -m unittest discover -s tests"""
import importlib.util
import io
import json
import shutil
import sys
import threading
import unittest
import uuid
import warnings
from pathlib import Path

from PIL import Image, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "PolaroidTool.py"


def load_module():
    spec = importlib.util.spec_from_file_location("polaroid_fixed_tests", SOURCE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


m = load_module()


class FontAndCaptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fonts = m.discover_fonts()
        cls.chosen = m.pick_default_font(cls.fonts)
        cls.font_path = cls.fonts[cls.chosen]

    def test_default_font_supports_russian(self):
        self.assertTrue(self.chosen)
        self.assertTrue(m.font_supports_text(self.font_path,
                                            "Фотография и подпись, Ёё 2026"))
        bundled = next((ROOT / "fonts").glob("*.ttf"))
        self.assertFalse(m.font_supports_text(str(bundled), "Фотография"))

    def test_pick_skips_latin_only_bundled_font(self):
        bundled = str(next((ROOT / "fonts").glob("*.ttf")))
        arial = Path(r"C:\Windows\Fonts\arial.ttf")
        if not arial.is_file():
            self.skipTest("Для проверки нужен системный Arial")
        picked = m.pick_default_font(
            {"Google Sans Flex": bundled, "Arial": str(arial)})
        self.assertEqual(picked, "Arial")

    def test_cyrillic_caption_is_rendered_with_real_glyphs(self):
        style = m.STYLES[0]
        layout = m.default_layout(style)
        image = m.render_caption(
            "Лето 2026 — тест подписи", self.font_path,
            round(style.w * m.PX_PER_MM_EXPORT * layout[2]),
            style.w * m.PX_PER_MM_EXPORT * 0.92)
        self.assertIsNotNone(image)
        # У настоящих букв много пикселей, у «тофу»-квадратиков тоже, поэтому
        # отдельно проверяем покрытие глифов выбранным шрифтом.
        self.assertTrue(m.font_supports_text(self.font_path,
                                            "Лето тест подписи"))
        self.assertGreater(image.width, 100)
        self.assertGreater(image.getbbox()[3] - image.getbbox()[1], 20)

    def test_long_word_is_split_and_truncated(self):
        font_path = self.font_path
        font_px = 84
        max_width = 956.0
        font = ImageFont.truetype(font_path, font_px)
        lines = m.fit_text("W" * 90, font, max_width, 3)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("..."))
        self.assertTrue(all(font.getlength(line) <= max_width for line in lines))
        image = m.render_caption("W" * 90, font_path, font_px, max_width)
        self.assertLessEqual(image.width, max_width + 2)

    def test_regular_text_wraps_to_three_lines(self):
        font_path = self.font_path
        font = ImageFont.truetype(font_path, 48)
        text = ("Это длинная подпись для проверки переноса слов по строкам "
                "без выхода за границы карточки")
        lines = m.fit_text(text, font, 600.0, 3)
        self.assertLessEqual(len(lines), 3)
        self.assertTrue(all(font.getlength(line) <= 600.0 for line in lines))
        self.assertTrue(lines[-1].endswith("..."))

    def test_caption_uses_fallback_for_unsupported_glyphs(self):
        bundled = str(next((ROOT / "fonts").glob("*.ttf")))
        old = m.CAPTION_FALLBACK_FONT
        m.CAPTION_FALLBACK_FONT = self.font_path
        try:
            self.assertEqual(m.caption_font_path("Привет, лето", bundled),
                             self.font_path)
            self.assertEqual(m.caption_font_path("Hello 2026", bundled),
                             bundled)
        finally:
            m.CAPTION_FALLBACK_FONT = old


class ImageInputTests(unittest.TestCase):
    def setUp(self):
        # Не используем tempfile: в Python 3.15 он ужесточает права каталога,
        # что мешает запуску тестов внутри рабочей песочницы DSH.
        self.dir = Path(__file__).parent / ("_work_" + uuid.uuid4().hex)
        self.dir.mkdir()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_transparent_rgba_png_becomes_white(self):
        path = self.dir / "alpha.png"
        image = Image.new("RGBA", (30, 30), (0, 0, 0, 0))
        image.paste((220, 30, 30, 255), (5, 5, 25, 25))
        image.save(path)
        for loader in (m.load_image, lambda p: m.load_reduced(p, 1000)):
            loaded = loader(path)
            self.assertEqual(loaded.mode, "RGB")
            self.assertEqual(loaded.getpixel((0, 0)), (255, 255, 255))
            self.assertEqual(loaded.getpixel((15, 15)), (220, 30, 30))
        style = m.STYLES[0]
        exported = m.load_for_export(path, style, (0, 0, 100), 500, 0)
        self.assertEqual(exported.getpixel((0, 0)), (255, 255, 255))

    def test_palette_transparency_png_becomes_white(self):
        path = self.dir / "palette.png"
        image = Image.new("P", (20, 20), 0)
        image.putpalette([0, 0, 0, 0, 200, 0] + [0, 0, 0] * 254)
        image.info["transparency"] = 0
        image.save(path, transparency=0)
        loaded = m.load_image(path)
        self.assertEqual(loaded.getpixel((1, 1)), (255, 255, 255))
        self.assertEqual(m.load_reduced(path, 1000).getpixel((1, 1)),
                         (255, 255, 255))

    def test_oversized_image_is_rejected_before_decode(self):
        class FakeImage:
            size = (9000, 9000)

        with self.assertRaisesRegex(ValueError, "слишком большое"):
            m._ensure_safe_image_size(FakeImage())
        self.assertEqual(m.Image.MAX_IMAGE_PIXELS, m.MAX_IMAGE_PIXELS)
        self.assertIsNotNone(m.Image.MAX_IMAGE_PIXELS)

    def test_real_81mp_png_is_rejected_by_both_loaders(self):
        # 1-битный PNG весит килобайты, но содержит 81 млн пикселей.
        buffer = io.BytesIO()
        Image.new("1", (9000, 9000)).save(buffer, format="PNG")
        data = buffer.getvalue()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with self.assertRaisesRegex(ValueError, "слишком большое"):
                m.load_reduced(io.BytesIO(data), 1000)
            with self.assertRaisesRegex(ValueError, "слишком большое"):
                m.load_image(io.BytesIO(data))

    def test_icc_is_converted_for_pdf_and_preview(self):
        profiles = m.list_icc_profiles()
        adobe = next((p for p in profiles if p[0] == "Adobe RGB (1998)"), None)
        if adobe is None:
            self.skipTest("В системе нет профиля Adobe RGB (1998)")
        icc = Path(adobe[1]).read_bytes()
        src = self.dir / "adobe.jpg"
        Image.new("RGB", (1200, 1200), (200, 50, 50)).save(
            src, quality=100, subsampling=0, icc_profile=icc)
        style = m.STYLES[0]
        job = {"path": src, "style": style, "settings": (0, 0, 100),
               "caption": "", "layout": list(m.default_layout(style)),
               "rot": 0, "effect": None}
        k = m.PX_PER_MM_EXPORT
        center = (round((style.left + style.pw / 2) * k),
                  round((style.top + style.ph / 2) * k))
        pdf_card = Image.open(io.BytesIO(m.render_card_jpeg(job, None)))
        pdf_pixel = pdf_card.getpixel(center)
        print_pixel = m.render_card_image(
            dict(job, to_srgb=True), None).getpixel(center)
        preview_pixel = m.load_reduced(src, 1000).getpixel((600, 600))
        self.assertTrue(all(abs(a - b) <= 2
                            for a, b in zip(pdf_pixel, print_pixel)),
                        (pdf_pixel, print_pixel))
        self.assertTrue(all(abs(a - b) <= 2
                            for a, b in zip(preview_pixel, print_pixel)),
                        (preview_pixel, print_pixel))
        self.assertNotEqual(pdf_pixel[0], 200)

    def test_pdf_export_end_to_end_uses_srgb_path(self):
        src = ROOT / "samples" / "sample-1.jpg"
        style = m.STYLES[0]
        job = {"path": src, "style": style, "settings": (0, 0, 100),
               "caption": "", "layout": list(m.default_layout(style)),
               "rot": 0, "effect": None}
        pdf = self.dir / "out.pdf"
        result = m.export_pdf([job], None, pdf, threading.Event(),
                              lambda *_: None)
        self.assertGreater(result["size_mb"], 0.05)
        self.assertEqual(result["pages"], 1)
        self.assertEqual(result["failed"], [])
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
        self.assertIn(b"/Title (Polaroid Cards)", pdf.read_bytes())

    def _job(self, path):
        style = m.STYLES[0]
        return {"path": path, "style": style, "settings": (0, 0, 100),
                "caption": "", "layout": list(m.default_layout(style)),
                "rot": 0, "effect": None}

    def test_cancel_keeps_existing_pdf_and_removes_temp_file(self):
        pdf = self.dir / "existing.pdf"
        pdf.write_bytes(b"old-good-pdf")
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            m.export_pdf([self._job(ROOT / "samples" / "sample-1.jpg")],
                         None, pdf, cancel, lambda *_: None)
        self.assertEqual(pdf.read_bytes(), b"old-good-pdf")
        self.assertEqual(list(self.dir.glob(".polaroid_export_*")), [])

    def test_one_bad_job_is_skipped_and_good_page_is_saved(self):
        pdf = self.dir / "partial.pdf"
        good = self._job(ROOT / "samples" / "sample-1.jpg")
        bad = self._job(self.dir / "missing.jpg")
        result = m.export_pdf([good, bad], None, pdf, threading.Event(),
                              lambda *_: None)
        self.assertEqual(result["pages"], 1)
        self.assertEqual(len(result["failed"]), 1)
        self.assertIn("missing.jpg", result["failed"][0]["path"])
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
        self.assertEqual(list(self.dir.glob(".polaroid_export_*")), [])

    def test_all_failed_export_keeps_existing_file(self):
        pdf = self.dir / "existing.pdf"
        pdf.write_bytes(b"old-good-pdf")
        jobs = [self._job(self.dir / "missing1.jpg"),
                self._job(self.dir / "missing2.jpg")]
        with self.assertRaisesRegex(RuntimeError, "ни одной карточки"):
            m.export_pdf(jobs, None, pdf, threading.Event(),
                         lambda *_: None)
        self.assertEqual(pdf.read_bytes(), b"old-good-pdf")
        self.assertEqual(list(self.dir.glob(".polaroid_export_*")), [])

    @unittest.skipUnless(m.HEIF_SUPPORTED, "Нужен pillow-heif")
    def test_heic_is_supported_when_plugin_available(self):
        path = self.dir / "photo.heic"
        Image.new("RGB", (96, 64), (30, 120, 220)).save(path, format="HEIF")
        loaded = m.load_image(path)
        self.assertEqual(loaded.size, (96, 64))
        for got, expected in zip(loaded.getpixel((20, 20)),
                                 (30, 120, 220)):
            self.assertLessEqual(abs(got - expected), 15)
        self.assertEqual(m.load_reduced(path, 1000).size, (96, 64))
        pdf = self.dir / "heic.pdf"
        result = m.export_pdf([self._job(path)], None, pdf,
                              threading.Event(), lambda *_: None)
        self.assertEqual((result["pages"], len(result["failed"])), (1, 0))

    def test_required_gui_and_translation_tools_import(self):
        self.assertEqual(m.APP_VERSION, "2.0.0")
        self.assertEqual(m.PX_PER_MM_EXPORT, 300 / 25.4)
        m.load_settings()
        self.assertEqual(m.SETTINGS["bleed_v"], 2)
        with open(ROOT / "settings.json", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["bleed_mm"], 0.0)

    def test_saved_style_import_validates_geometry(self):
        good = {"name": "ok", "w": 100, "h": 120,
                "left": 5, "right": 5, "top": 5, "bottom": 5}
        huge = dict(good, name="huge", w=401)
        negative = dict(good, name="negative", left=-1)
        path = self.dir / "styles.json"
        path.write_text(json.dumps([good, huge, negative]), encoding="utf-8")
        with self.assertLogs(level="ERROR"):
            loaded = m.load_saved_styles(path)
        self.assertEqual([style.name for style in loaded], ["ok"])
        path.write_text("{}", encoding="utf-8")
        self.assertEqual(m.load_saved_styles(path), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
