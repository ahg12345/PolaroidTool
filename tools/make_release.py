# -*- coding: utf-8 -*-
"""Создаёт чистую папку релиза и portable ZIP из готовых сборок dist/."""
import argparse
import hashlib
import json
import os
import shutil
import stat
import zipfile
from pathlib import Path

VERSION = "2.1.0"
ROOT = Path(__file__).resolve().parents[1]


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def rmtree_force(path):
    """Удаляет папку, снимая атрибут read-only с сохранённых скриншотов."""
    if not path.exists():
        return

    def onerror(func, filename, exc):
        try:
            os.chmod(filename, stat.S_IWRITE | stat.S_IREAD)
            func(filename)
        except Exception:
            pass

    shutil.rmtree(path, onexc=onerror)


def copy_file(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return dst


def make_zip(source_dir, zip_path, arc_root=None):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as archive:
        for path in sorted(source_dir.rglob("*")):
            if not path.is_file():
                continue
            arcname = path.relative_to(source_dir)
            if arc_root:
                arcname = Path(arc_root) / arcname
            archive.write(path, arcname.as_posix())
    return zip_path


def source_allowed(relative):
    parts = relative.parts
    if not parts:
        return False
    if any(p in ("__pycache__", ".export_cache", ".project_cache",
                 "build", "dist") for p in parts):
        return False
    if relative.name.endswith((".pyc", ".log", ".ptproj", ".ptpack",
                                ".tmp", ".bak")):
        return False
    if relative.name in (".autosave.ptproj", "style_presets.json"):
        return False
    if parts[0] == "tests" and any(p.startswith("_work_") for p in parts):
        return False
    if parts[0] == "verification" and relative.suffix.lower() in (".png",):
        return True
    allowed_dirs = {".github", "assets", "fonts", "print_test", "samples",
                    "screenshots", "tests", "tools", "verification"}
    if len(parts) > 1:
        return parts[0] in allowed_dirs
    return (relative.name.endswith((
        ".py", ".json", ".md", ".txt")) or relative.name in (
            "LICENSE", ".gitignore"))


def build_source_zip(destination):
    staging = (ROOT.parent / "polaroid-review" /
               f"source_staging_{os.getpid()}")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(ROOT)
        if not source_allowed(relative):
            continue
        target = staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    make_zip(staging, destination, arc_root=f"PolaroidTool-{VERSION}")
    shutil.rmtree(staging, ignore_errors=True)
    return destination


START_HERE = """POLAROID TOOL 2.1.0 — ЧТО ВЫБРАТЬ
=========================================

1) Обычная установка (рекомендуется)
   Запустите: PolaroidTool-Setup-2.1.0.exe
   Устанавливается для текущего пользователя, права администратора не нужны.
   Будет создан ярлык в «Пуск», по желанию — на рабочем столе и ассоциации
   файлов .ptproj / .ptpack. Удаление — через «Программы и компоненты».

2) Portable (без установки)
   Распакуйте PolaroidTool-Portable-2.1.0.zip целиком в любую папку
   и запустите PolaroidTool.exe. Настройки, проекты и логи будут храниться
   рядом с exe. Папку _internal не удаляйте и не разделяйте с exe.
   Внутри также есть консольный PolaroidToolCLI.exe.

3) Один exe без установки
   PolaroidTool-2.1.0-windows-x64.exe — самодостаточный файл.
   При первом запуске он создаст settings.json и custom_styles.json рядом с собой.

4) Командная строка (пакетная обработка без GUI)
   PolaroidToolCLI-2.1.0.exe --help
   PolaroidToolCLI-2.1.0.exe --input "C:\\photos" --output "C:\\out" --formats pdf,jpg,zip
   (для установленной версии: PolaroidToolCLI.exe --help)

ПЕРВЫЙ ЗАПУСК
   При первом запуске откроется краткая инструкция из четырёх шагов.
   Кнопки: «Начать работу», «Загрузить примеры», «Выбрать мои фотографии».
   Повторно открыть её можно в меню «Помощь» → «Инструкция для новичка…».
   Язык переключается в меню «Параметры» → «Язык / Language» (22 языка).

ЦЕЛОСТНОСТЬ ФАЙЛОВ
   SHA256SUMS.txt — контрольные суммы. В PowerShell:
   Get-FileHash .\\PolaroidTool-Setup-2.1.0.exe -Algorithm SHA256
   Сравните с соответствующей строкой в SHA256SUMS.txt.

ПОДПИСЬ
   Файлы не подписаны коммерческим сертификатом. При загрузке из интернета
   Windows SmartScreen может показать «Неизвестный издатель» — проверьте SHA-256
   и запускайте только файлы из официального GitHub Release.

ДОКУМЕНТАЦИЯ
   README.md — подробно по-русски; README.en.md — English; CHANGELOG.md —
   история версий; LICENSE — MIT; THIRD_PARTY_NOTICES.md — сторонние компоненты.
   verification/BUILD_VERIFICATION.md — как проверялись готовые exe.
"""


def start_here_text():
    path = ROOT / "START_HERE_RU.txt"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return START_HERE


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT.parent / "release" /
                                             f"PolaroidTool-{VERSION}"))
    parser.add_argument("--source-only", action="store_true")
    args = parser.parse_args()
    out = Path(args.out).resolve()
    rmtree_force(out)
    out.mkdir(parents=True)
    dist = ROOT / "dist"
    if args.source_only:
        build_source_zip(out / f"PolaroidTool-{VERSION}-source.zip")
        return

    onefile = dist / "onefile" / "PolaroidTool.exe"
    cli = dist / "cli" / "PolaroidToolCLI.exe"
    installer = dist / "installer" / f"PolaroidTool-Setup-{VERSION}.exe"
    portable_dir = dist / "portable" / "PolaroidTool"
    for required in (onefile, cli, installer, portable_dir):
        if not required.exists():
            raise SystemExit(f"Не найден результат сборки: {required}")

    artifacts = {}
    artifacts[f"PolaroidTool-{VERSION}-windows-x64.exe"] = copy_file(
        onefile, out / f"PolaroidTool-{VERSION}-windows-x64.exe")
    artifacts[f"PolaroidToolCLI-{VERSION}.exe"] = copy_file(
        cli, out / f"PolaroidToolCLI-{VERSION}.exe")
    artifacts[f"PolaroidTool-Setup-{VERSION}.exe"] = copy_file(
        installer, out / f"PolaroidTool-Setup-{VERSION}.exe")

    portable_stage = out / "_portable_stage" / f"PolaroidTool-{VERSION}-portable"
    if portable_stage.parent.exists():
        shutil.rmtree(portable_stage.parent)
    shutil.copytree(portable_dir, portable_stage)
    shutil.copy2(cli, portable_stage / "PolaroidToolCLI.exe")
    for doc in ("README.md", "README.en.md", "CHANGELOG.md", "LICENSE",
                "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / doc, portable_stage / doc)
    (portable_stage / "START_HERE_RU.txt").write_text(
        start_here_text(), encoding="utf-8")
    portable_zip = out / f"PolaroidTool-Portable-{VERSION}.zip"
    make_zip(portable_stage, portable_zip,
             arc_root=f"PolaroidTool-{VERSION}-portable")
    shutil.rmtree(portable_stage.parent, ignore_errors=True)
    artifacts[portable_zip.name] = portable_zip

    for doc in ("README.md", "README.en.md", "CHANGELOG.md", "LICENSE",
                "THIRD_PARTY_NOTICES.md"):
        copy_file(ROOT / doc, out / doc)
    (out / "START_HERE_RU.txt").write_text(start_here_text(), encoding="utf-8")
    copy_file(ROOT / "assets" / "icon_256.png", out / "PolaroidTool-icon.png")

    artifacts[f"PolaroidTool-{VERSION}-source.zip"] = build_source_zip(
        out / f"PolaroidTool-{VERSION}-source.zip")

    lines = []
    manifest = {"app": "Polaroid Tool", "version": VERSION,
                "built": "2026-12-22", "files": []}
    for name, path in artifacts.items():
        digest = sha256(path)
        lines.append(f"{digest}  {name}")
        manifest["files"].append({"name": name, "bytes": path.stat().st_size,
                                  "sha256": digest})
    (out / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n",
                                         encoding="utf-8")
    (out / "RELEASE_INDEX.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
