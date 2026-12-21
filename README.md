# Polaroid Tool 2.0

**Настольная мастерская моментальных фотографий для Windows.**
Загрузите снимки, выберите формат Polaroid / Instax / ZINK, кадрируйте,
добавьте подпись и эффект, экспортируйте PDF, изображения или печатайте
сразу на EPSON L8050 / L3210.

<img src="assets/icon_256.png" width="72" align="right" alt="Иконка Polaroid Tool">

![Главное окно](screenshots/after_loaded_1320x960.png)

[English README](README.en.md) · [Журнал изменений](CHANGELOG.md) ·
[Печатный чек-лист](PRINT_CHECKLIST.md) ·
[Короткая инструкция](GUIDE_SHORT_RU.md) ·
[Подробное руководство](USER_GUIDE_RU.md) ·
[Текст для GitHub Releases](GITHUB_RELEASE_BODY_RU.md)

## Возможности

### Основа

- 16 плёночных форматов: Polaroid 600 / i-Type, SX-70, Go, Spectra, Ч/Б,
  Instax Mini / Square / Wide / Monochrome, ZINK, Kodak, Fujifilm FP-100C
  и другие; плюс свой размер с проверкой геометрии.
- Живой предпросмотр на Qt: кадрирование мышью, масштаб, поворот,
  перемещение подписи, 12 эффектов «моментальной печати».
- Подписи с переносом строк, автоматическим fallback шрифтов и кириллицей.
- Проекты `.ptproj`, экспорт PDF (300 dpi, sRGB), печать через драйвер
  Windows или Qt с учётом аппаратных полей, формы без полей, меток реза.
- Undo/Redo, Drag-and-Drop, HEIC/HEIF, ICC → sRGB, защита от огромных файлов.
- Анимации синхронизированы с монитором через `FrameClock` (DWM/vsync на
  Windows, QTimer по `QScreen.refreshRate()` как fallback).
- Своя иконка в окне, на панели задач, в exe, установщике и ярлыках.
- При первом запуске — пошаговая инструкция на выбранном языке:
  «Начать работу», «Загрузить примеры» или «Выбрать мои фотографии».

### 20 фишек версии 2.0

1. **Экспорт одной карточки и пачки в JPG / PNG / WebP** — с sRGB-профилем.
2. **Печатные листы** A4 / A3 / A5 / 10×15 / 13×18 / Letter в PDF, PNG, JPG
   или WebP: копии, зазоры, поля и метки реза.
3. **Шаблоны подписей:** `{index}`, `{total}`, `{filename}`, `{stem}`,
   `{date}`, `{exif_date}` — применяются сразу ко всем фото.
4. **Пресеты оформления:** 7 встроенных + свои; применение, экспорт и импорт
   `.ptpreset` для обмена в Issues/Discussions.
5. **Автосохранение сессии, восстановление после закрытия и недавние проекты.**
6. **Сравнение «Оригинал / Эффект»** одной кнопкой в предпросмотре.
7. **Пресеты печати** — сохраняют принтер, бумагу, носитель, поля, цвет,
   безрамочный режим и DEVMODE-настройки.
8. **Кадрирование по лицу** (опционально `opencv-python-headless`), иначе
   используется центрирование по яркости.
9. **CLI/headless-режим** для пакетной обработки без GUI.
10. **22 языка интерфейса:** русский, украинский, английский, китайский, хинди,
    испанский, французский, арабский, бенгальский, португальский, урду,
    индонезийский, немецкий, японский, суахили, маратхи, телугу, турецкий,
    тайский, тамильский, вьетнамский, корейский.
11. **Копировать карточку в буфер обмена** (`Ctrl+Shift+C`).
12. **Экспорт пачки изображений в ZIP** с `manifest.json`.
13. **Переносимый проект одним файлом `.ptpack`** — фото внутри архива,
    открывается на другом ПК.
14. **Избранные фото** (`Ctrl+D`) и фильтр «Только избранные».
15. **Информация о фото и EXIF:** размер, ICC, камера, модель, дата съёмки.
16. **Шаблоны имён файлов:** `{index:02d}_{stem}_{date}` и другие.
17. **Диагностика:** версии зависимостей, шрифты, ICC, принтеры, экран и
    источник кадров; отчёт копируется в буфер.
18. **Встроенный тестовый печатный лист** с цветовой мишенью и сеткой 2×2.
19. **Поиск фото по имени** (`Ctrl+F`).
20. **Drag-and-Drop проектов `.ptproj` и `.ptpack`** прямо в окно.

## Готовые сборки для Windows

В папке релиза лежат готовые файлы — Python устанавливать не нужно:

| Файл | Для чего |
|---|---|
| `PolaroidTool-Setup-2.0.0.exe` | Установщик: меню «Пуск», ярлык на рабочем столе, удаление через «Программы и компоненты», опционально ассоциации `.ptproj` / `.ptpack`. Устанавливается для текущего пользователя без прав администратора. |
| `PolaroidTool-Portable-2.0.0.zip` | Portable-версия: распакуйте в любую папку и запустите `PolaroidTool.exe`. Настройки, проекты и логи хранятся рядом с exe. |
| `PolaroidTool-2.0.0-windows-x64.exe` | Один самодостаточный exe без установки. |
| `PolaroidToolCLI-2.0.0.exe` | Консольная версия для пакетной обработки (см. `--help`). |
| `SHA256SUMS.txt` | Контрольные суммы всех файлов. |

Установщик и exe имеют встроенную версию 2.0.0 и иконку. Файлы не подписаны
коммерческим сертификатом: при загрузке из интернета SmartScreen может
попросить подтвердить запуск. Сверяйте SHA-256.

## Установка из исходников

Требуется Windows 10/11 и Python 3.11+ (проверено на Python 3.15.2).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python PolaroidTool.py
```

Опционально для кадрирования по лицу:

```powershell
python -m pip install -r requirements-optional.txt
```

## CLI

```powershell
# Справка
python PolaroidTool.py --cli --help

# Всё сразу: PDF, JPG, PNG, ZIP и печатный лист A4
python PolaroidTool.py --cli `
  --input "C:\photos" --output "C:\out" `
  --formats pdf,jpg,png,zip `
  --style "Polaroid 600 / i-Type" --effect polaroid600 `
  --caption "{exif_date} · {index:02d}/{total}" `
  --name-template "{index:02d}_{stem}" --quality 95 `
  --sheet A4 --sheet-format pdf
```

Полезные команды:

```powershell
python PolaroidTool.py --cli --list-styles
python PolaroidTool.py --cli --list-presets
python PolaroidTool.py --cli --diagnose
python PolaroidTool.py --cli --version
```

Результат CLI — JSON в stdout; прогресс идёт в stderr. Ошибочные файлы
пропускаются и перечисляются в `failed`.

## Тесты

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONDONTWRITEBYTECODE = "1"
python -m unittest discover -s tests -p "test_*.py" -v
$env:QT_QPA_PLATFORM = "offscreen"
$env:POLAROID_NO_RECOVERY = "1"
python tests/gui_smoke.py
python tests/release_gui_smoke.py
python tests/frame_clock_probe.py
python tests/stress_export.py
```

Тесты запускают исходный `.py`; готовые exe проверены отдельно (см.
`verification/BUILD_VERIFICATION.md`).

## Сборка exe и установщика

```powershell
python -m pip install pyinstaller
powershell -ExecutionPolicy Bypass -File tools/build_windows.ps1
# Inno Setup 6.7+ или 7 (ISCC.exe должен быть в PATH):
iscc tools/PolaroidTool.iss
```

Скрипт собирает одиночный `PolaroidTool.exe`, консольный
`PolaroidToolCLI.exe` и portable-папку в `dist/`. Установщик берёт portable-
папку и `PolaroidToolCLI.exe` из `dist/`.

## Принтеры и печать

Драйверы EPSON L8050 и L3210 проверены на уровне возможностей:
формы бумаги, разрешение, поля, безрамочная форма L8050.
Перед реальной печатью пройдите [чек-лист](PRINT_CHECKLIST.md):
он содержит ожидаемые размеры и отступы для 10×15 с полями / без полей и A4.

## Структура

```
PolaroidTool.py   основное приложение (PySide6)
polaroid_i18n.py                        загрузчик переводов
polaroid_translations.json              офлайн-каталог 22 языков
requirements.txt                        основные зависимости
requirements-optional.txt               OpenCV для поиска лиц
assets/                                 иконка приложения (ICO/PNG)
tools/                                  сборка exe/установщика, иконка, переводы
tests/                                  автотесты и GUI smoke
print_test/                             тестовая мишень
screenshots/                            скриншоты для README
verification/                           JSON-отчёты проверок
.github/                                CI и шаблоны Issues
```

## Лицензия

Код — [MIT](LICENSE). Сторонние библиотеки и шрифты — см.
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Перед публикацией
убедитесь, что у вас есть права на исходные фото, шрифт из `fonts/` и
названия Polaroid/Instax (товарные знаки принадлежат их владельцам).

## Обратная связь

Присылайте Issues с примером фото/настроек и, для проблем печати, фото
отпечатка с линейкой, `polaroid_tool.log` и заполненный чек-лист.
