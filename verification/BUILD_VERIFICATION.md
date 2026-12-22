# Проверка сборки Polaroid Tool 2.2.0

Дата сборки: 22.12.2026  
Windows-среда: Windows 10.0.26320 x64, Python 3.15.2, PyInstaller 6.22.3,
Inno Setup 6.7.4 (ISCC).

## Артефакты 2.2.0

| Файл | Размер, байт | SHA-256 |
|---|---:|---|
| `PolaroidTool-2.2.0-windows-x64.exe` | 73256738 | `b40f0fc2598541abb186be4e13423bb5d1cb23b0d2af02a7ac1811f0ef2e3220` |
| `PolaroidToolCLI-2.2.0.exe` | 73261610 | `5a313b7e5496871a646fcdf0d1d83b613af2c25183fac15fcd1446d322290939` |
| `PolaroidTool-Setup-2.2.0.exe` | 125204202 | `2e155f8670c0bbb3d8a85f81352d6f8de8d62f9e30f0bc60efdcac5260bcaf81` |
| `PolaroidTool-Portable-2.2.0.zip` | 148154045 | `95105f207d08457bb17c6d2a4deb22e2d2c20169da001e9f4b7a79928da78e0c` |
| `PolaroidTool-2.2.0-source.zip` | см. `SHA256SUMS.txt` | см. `SHA256SUMS.txt` |

Контрольные суммы и размеры продублированы в `SHA256SUMS.txt` и
`RELEASE_INDEX.json` рядом с файлами релиза. FileVersion готовых exe —
`2.2.0.0`; ProductName — `Polaroid Tool`.

## Что нового в 2.2.0 и как проверено

- **Разрешение экспорта 150 / 300 / 600 DPI.** Единый запрос для текущей
  карточки, пакетного экспорта и ZIP; выбор хранится в `settings.json`.
  В CLI — `--dpi`. Юнит-тест проверяет размеры и реальный экспорт:
  300 DPI → 1039×1264, 150 DPI → 520×632; также проверяется поле `dpi`
  в `manifest.json` ZIP. Готовый `PolaroidToolCLI-2.2.0.exe` с
  `--dpi 150` создал JPG 520×632.
- **Положение и прозрачность водяного знака.** Семь позиций и диапазон
  25–100 %; значения сохраняются в проекте, учитываются в предпросмотре,
  PDF, печати, изображениях и CLI (`--watermark-position`,
  `--watermark-opacity`). Для читаемости на фото добавлен тонкий светлый
  контур. GUI-тест открывает диалоги позиции и прозрачности, проверяет
  итоговые значения `center` и `100`. Готовый CLI с центрированной
  подписью и DPI 150 дал JPG, отличающийся от версии без знака.
- **Цветовые сценарии.** «Яркие цвета», «Тёплый вечер», «Прохладный день»,
  «Мягкий портрет», «Чёрно-белое», «Кино», «Без изменений». GUI-тест
  применяет сценарий «Яркие цвета» и проверяет ползунки
  (`saturation=22`); юнит-тест — изменение пикселей; `Ctrl+Z` работает
  через общий снимок состояния.
- **Оптимизация экспорта.** sRGB-профиль и ICC-байты создаются один раз
  (`lru_cache`), при сохранении RGB-карточки и цветокоррекции убраны
  лишние полные копии изображения. Микробенчмарк на одном ПК:
  сохранение 18 JPG 1039×1264 качества 95 — 0.5398 с в 2.1.0 против
  0.4948 с в 2.2.0, то есть примерно **на 8.3 % быстрее**
  (`verification/export_benchmark.json`). Это короткий замер, а не
  гарантия для любого компьютера; ускорение цветокоррекции не заявляется.
- **Экспериментальные Linux/macOS сборки.** Добавлен ручной workflow
  `cross-platform-test.yml`: matrix `ubuntu-latest` и `macos-latest`,
  PyInstaller onedir GUI + onefile CLI, smoke-экспорт с DPI 150 и
  центрированным водяным знаком, unit-тесты, выгрузка архивов в Artifacts.

## Тесты исходников

- `python -m unittest discover -s PolaroidTool/tests -p "test_*.py" -q` —
  **29/29 OK**.
- `tests/gui_smoke.py` — код 0.
- `tests/release_gui_smoke.py` — код 0. В отчёте
  `verification/release_gui_report.json` подтверждены `features_2_1` и
  `features_2_2`: порядок, поворот влево, цветокоррекция, водяной знак,
  цветовой сценарий, позиция/прозрачность знака, выбор DPI.
- Каталог переводов: **493 строки × 22 языка**, пропусков нет.

## Проверка готовых Windows-файлов

Запускался `polaroid-review/test_packaged.py --release release/PolaroidTool-2.2.0`
в чистой папке `polaroid-review/package_test`.

### Одиночный exe и Portable

- `PolaroidTool-2.2.0-windows-x64.exe`: запустился, видны основное окно
  `Polaroid Tool` и «Добро пожаловать в Polaroid Tool»; созданы настройки
  и лог; `onboarding_seen=false` до закрытия инструкции.
- `PolaroidTool-Portable-2.2.0.zip`: распакован в чистую папку; в корне
  `PolaroidTool.exe`, `PolaroidToolCLI.exe`, `_internal/`, README,
  CHANGELOG, LICENSE, THIRD_PARTY_NOTICES, START_HERE_RU.txt; после
  запуска видны оба окна; CLI Portable сообщает `2.2.0`.

### Консольный exe

`PolaroidToolCLI-2.2.0.exe`:

- `--version` → `2.2.0`, код 0;
- `--cli --input sample-1.jpg --formats jpg,pdf --quiet` → код 0,
  `ok=true`, созданы `01_sample-1.jpg` и `cards.pdf`, `failed=[]`;
- экспорт с `--dpi 150 --watermark Author --watermark-position center
  --watermark-opacity 100` → код 0, JPG 520×632, байты отличаются от
  варианта без водяного знака (`cli_watermark_changed_bytes=true`).

### Установщик

`PolaroidTool-Setup-2.2.0.exe` собран Inno Setup 6.7.4 без ошибок
(журнал `polaroid-review/inno_build_22.log`), FileVersion `2.2.0.0`.

**Ограничение:** среда DSH запрещает запись ярлыков в Start Menu/Desktop
и ключа удаления HKCU токену процесса, поэтому полный цикл установки и
удаления на обычном рабочем столе не наблюдался. Перед раздачей стоит
один раз проверить установщик вручную.

### Подпись

Все exe имеют статус `NotSigned` — коммерческого сертификата подписи кода
нет. SmartScreen может показать «Неизвестный издатель»; сверяйте SHA-256.
