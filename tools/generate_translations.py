# -*- coding: utf-8 -*-
"""Генерирует офлайн-каталог переводов через публичный endpoint Google Translate.

Запускается только разработчиком при обновлении строк; приложению сеть не нужна.
"""
import ast
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "PolaroidTool.py"
TARGET = ROOT / "polaroid_translations.json"
sys.path.insert(0, str(ROOT))
import polaroid_i18n as i18n


def collect_strings():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                docstrings.add(id(first.value))
    joined_constants = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for value in node.values:
                if isinstance(value, ast.Constant):
                    joined_constants.add(id(value))
    values = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if id(node) in docstrings or id(node) in joined_constants:
            continue
        text = node.value
        if len(text.strip()) < 2 or not re.search("[А-Яа-яЁё]", text):
            continue
        # Служебные строки логов/форматов не нужны в UI-каталоге.
        if text.startswith("%") or text in ("ru",):
            continue
        values.add(text)
    return sorted(values, key=lambda s: (-len(s), s))


def request_translation(lines, lang):
    text = "\n".join(lines)
    url = ("https://translate.googleapis.com/translate_a/single"
           "?client=gtx&sl=ru&dt=t&tl=" + urllib.parse.quote(lang)
           + "&q=" + urllib.parse.quote(text))
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
            pieces = [seg[0] for seg in data[0] if seg and seg[0]]
            return "".join(pieces)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(1.5 * (attempt + 1))


def translate_many(strings, lang):
    result = {}
    single = [s for s in strings if "\n" in s]
    batch = [s for s in strings if "\n" not in s]
    for i in range(0, len(batch), 35):
        chunk = batch[i:i + 35]
        try:
            raw = request_translation(chunk, lang)
            parts = raw.split("\n")
            if len(parts) == len(chunk):
                for original, translated in zip(chunk, parts):
                    result[original] = translated.strip() or original
            else:
                raise ValueError("line count mismatch")
        except Exception:
            for original in chunk:
                try:
                    translated = request_translation([original], lang)
                    result[original] = translated.strip() or original
                except Exception:
                    result[original] = original
        print(f"\r{lang}: {min(i + len(chunk), len(batch))}/{len(batch)}   ",
              end="", flush=True)
        time.sleep(0.03)
    for index, original in enumerate(single, 1):
        try:
            translated = request_translation([original], lang)
            # Длинные многострочные сообщения: сохраняем перевод как есть.
            result[original] = translated or original
        except Exception:
            result[original] = original
        if index % 10 == 0:
            print(f"\r{lang}: multiline {index}/{len(single)}   ", end="",
                  flush=True)
    print()
    return result


def main():
    strings = collect_strings()
    print("Strings:", len(strings))
    catalog = {}
    if TARGET.exists():
        try:
            catalog = json.loads(TARGET.read_text(encoding="utf-8"))
        except Exception:
            catalog = {}
    languages = [code for code in i18n.LANGUAGES if code != "ru"]
    for code in languages:
        missing = [s for s in strings if code not in catalog.get(s, {})]
        if not missing:
            print("skip", code)
            continue
        translations = translate_many(missing, code)
        for source, translated in translations.items():
            catalog.setdefault(source, {})[code] = translated
        TARGET.write_text(json.dumps(catalog, ensure_ascii=False, indent=2),
                          encoding="utf-8")
        print("saved", code)


if __name__ == "__main__":
    main()
