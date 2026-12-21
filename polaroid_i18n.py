# -*- coding: utf-8 -*-
"""Минимальная система переводов Polaroid Tool (20 языков, без сети)."""
import json
from pathlib import Path

# Код, самоназвание. Порядок удобен для меню.
LANGUAGES = {
    "ru": "Русский",
    "en": "English",
    "zh-CN": "简体中文",
    "hi": "हिन्दी",
    "es": "Español",
    "fr": "Français",
    "ar": "العربية",
    "bn": "বাংলা",
    "pt": "Português",
    "ur": "اردو",
    "id": "Bahasa Indonesia",
    "de": "Deutsch",
    "ja": "日本語",
    "sw": "Kiswahili",
    "mr": "मराठी",
    "te": "తెలుగు",
    "th": "ไทย",
    "tr": "Türkçe",
    "ta": "தமிழ்",
    "uk": "Українська",
    "vi": "Tiếng Việt",
    "ko": "한국어",
}
RTL_LANGUAGES = {"ar", "ur"}
_current = "ru"
_catalog = {}


def language_names():
    return dict(LANGUAGES)


def current_language():
    return _current


def is_rtl(code=None):
    return (code or _current) in RTL_LANGUAGES


def available_links():
    return dict(_catalog)


def load_catalog(path=None):
    global _catalog
    if path is None:
        path = Path(__file__).resolve().parent / "polaroid_translations.json"
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        _catalog = data if isinstance(data, dict) else {}
    except Exception:
        _catalog = {}
    return _catalog


def set_language(code):
    global _current
    _current = code if code in LANGUAGES else "ru"
    if not _catalog:
        load_catalog()
    return _current


def translate(text):
    if not isinstance(text, str) or _current == "ru":
        return text
    entry = _catalog.get(text)
    if isinstance(entry, dict):
        return entry.get(_current) or text
    return text


load_catalog()
