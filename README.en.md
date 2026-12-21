# Polaroid Tool 2.0

**A desktop instant-photo studio for Windows.** Load photos, pick a
Polaroid / Instax / ZINK frame, crop, add a caption and a film effect,
then export PDFs/images or print directly to EPSON L8050 / L3210.

<img src="assets/icon_256.png" width="72" align="right" alt="Polaroid Tool icon">

![Main window](screenshots/after_loaded_1320x960.png)

[Русский README](README.md) · [Changelog](CHANGELOG.md) ·
[Print checklist](PRINT_CHECKLIST.md) ·
[Quick guide (RU)](GUIDE_SHORT_RU.md) ·
[Full user guide (RU)](USER_GUIDE_RU.md) ·
[GitHub release text (RU)](GITHUB_RELEASE_BODY_RU.md)

## Core

- 16 instant-film formats + custom frame sizes.
- Mouse crop, zoom, rotation, draggable captions, 12 film effects.
- Cyrillic-aware font fallback, ICC → sRGB, HEIC/HEIF, Undo/Redo and
  Drag-and-Drop.
- 300 dpi PDF export, multi-page printing with hardware margins, borderless
  forms and cut marks.
- Monitor-synchronised UI animations (`FrameClock`: DWM/vsync on Windows,
  `QScreen.refreshRate()` fallback).
- Custom icon in the window, taskbar, executables, installer and shortcuts.
- First-run guide: four steps, “Load examples” and “Choose my photos”.

## 20 features in 2.0

1. Single-card and batch export to JPG / PNG / WebP.
2. Print sheets A4/A3/A5/10×15/13×18/Letter to PDF/PNG/JPG/WebP.
3. Caption templates (`{index}`, `{total}`, `{date}`, `{exif_date}`, …).
4. Style presets (built-in + custom, `.ptpreset` import/export).
5. Session autosave/recovery and recent projects.
6. Before/after effect comparison.
7. Named print presets (printer, paper, media, margins, colour, DEVMODE).
8. Optional face-centred crop (`opencv-python-headless`).
9. Headless CLI for batch processing.
10. 22-language UI catalog including Thai and Ukrainian
    (see `polaroid_translations.json`).
11. Copy current card to clipboard (`Ctrl+Shift+C`).
12. Batch image ZIP with `manifest.json`.
13. Portable single-file `.ptpack` projects.
14. Favorites (`Ctrl+D`) and “favorites only” filter.
15. Photo/EXIF information dialog.
16. File-name templates (`{index:02d}_{stem}_{date}`).
17. Diagnostics report (versions, fonts, ICC, printers, display).
18. Built-in test print sheet.
19. Find photo by name (`Ctrl+F`).
20. Drag-and-drop `.ptproj` / `.ptpack` projects into the window.

## Ready Windows builds

- `PolaroidTool-Setup-2.0.0.exe` — per-user installer, Start Menu shortcut,
  optional desktop icon and `.ptproj` / `.ptpack` associations.
- `PolaroidTool-Portable-2.0.0.zip` — extract anywhere, run
  `PolaroidTool.exe`; settings and projects stay beside the exe.
- `PolaroidTool-2.0.0-windows-x64.exe` — single standalone executable.
- `PolaroidToolCLI-2.0.0.exe` — console build for batch work.
- `SHA256SUMS.txt` — checksums.

The builds embed version 2.0.0 and the app icon. They are not signed with a
commercial certificate, so SmartScreen may ask for confirmation; verify SHA-256.

## Install from source

Windows 10/11, Python 3.11+ (tested on 3.15.2):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python PolaroidTool.py
```

Optional face detection:

```powershell
python -m pip install -r requirements-optional.txt
```

## CLI

```powershell
python PolaroidTool.py --cli --help

python PolaroidTool.py --cli `
  --input "C:\photos" --output "C:\out" `
  --formats pdf,jpg,png,zip --effect polaroid600 `
  --caption "{exif_date} · {index:02d}/{total}" `
  --sheet A4 --sheet-format pdf --quiet
```

The CLI writes JSON to stdout, progress to stderr, and skips unreadable
files while reporting them in `failed`.

## Tests

```powershell
$env:PYTHONIOENCODING = "utf-8"
python -m unittest discover -s tests -p "test_*.py" -v
$env:QT_QPA_PLATFORM = "offscreen"
$env:POLAROID_NO_RECOVERY = "1"
python tests/gui_smoke.py
python tests/release_gui_smoke.py
python tests/frame_clock_probe.py
```

## Building executables

```powershell
python -m pip install pyinstaller
powershell -ExecutionPolicy Bypass -File tools/build_windows.ps1
iscc tools/PolaroidTool.iss   # Inno Setup 6.7+ or 7 in PATH
```

The script builds the standalone GUI exe, console CLI exe and the portable
directory under `dist/`. The installer takes the portable files from there.

## License

Code is licensed under [MIT](LICENSE). Third-party libraries and fonts:
see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Polaroid, Instax and
other trademarks belong to their respective owners.
