# Проверка сборки Polaroid Tool 2.0.0

Дата: 21–22.12.2026  
Среда сборки: Windows 10.0.26320 x64, Python 3.15.2, PyInstaller 6.22.3,
Inno Setup 6.7.4 (ISCC).

## Артефакты

| Файл | Размер, байт | SHA-256 |
|---|---:|---|
| `PolaroidTool-2.0.0-windows-x64.exe` | 73220616 | `e513c70ab64179a81579c2b35decc6bb7d7d80cfe4dce740382701d13a3d5ee8` |
| `PolaroidToolCLI-2.0.0.exe` | 73224756 | `ad18fddb427569889365f8b1c1add0c4b9330e895356ce43591c49ffb63c8818` |
| `PolaroidTool-Setup-2.0.0.exe` | 125138335 | `6bad445cbfd7bdf33c82d8bc9c1d9ec420c7cb4a75dd0606848c99e29438e0b1` |
| `PolaroidTool-Portable-2.0.0.zip` | 148079193 | `5630fb91116bc9620a1c493ddd42efb4b34492210c6ff048c82b9e2147c0a873` |
| `PolaroidTool-2.0.0-source.zip` | см. `SHA256SUMS.txt` | см. `SHA256SUMS.txt` |

Контрольные суммы продублированы в `SHA256SUMS.txt` рядом с файлами.
После изменения исходников или пересборки хэши изменятся — сверяйте именно
файл `SHA256SUMS.txt` из конкретной папки релиза.

## Иконка и версия

- У всех трёх exe (`PolaroidTool.exe`, `PolaroidToolCLI.exe`,
  `PolaroidTool-Setup-2.0.0.exe`) проверено наличие ресурса группы иконок
  (`RT_GROUP_ICON`) и ресурса версии.
- `FileVersion` / `ProductVersion` = `2.0.0.0`, `ProductName` = `Polaroid Tool`.
- ICO: `assets/polaroid_tool.ico` (16–256 px), PNG: `assets/icon_256.png`.
  Иконка установлена у приложения, диалогов Welcome/Examples/Print,
  в панели задач (AppUserModelID `PolaroidTool.2.0.0`), в exe, установщике,
  ярлыках меню «Пуск» и рабочего стола.

## Тесты исходников

- `python -m unittest discover -s tests -p "test_*.py"` — **27/27 OK**.
- `tests/gui_smoke.py` — код 0.
- `tests/release_gui_smoke.py` — код 0. Среди проверок: применение пресета,
- Приветственное окно проверено в готовом exe: форматы JPG/PNG/WebP/HEIC/HEIF,
  выбор формата «Сверху»; скриншот `screenshots/welcome_dialog_packaged.png`.
  шаблон подписи, избранное, «Оригинал/Эффект», буфер обмена, PNG,
  поиск, автосохранение, сохранение и повторное открытие `.ptpack`,
  диагностика, переключение языка, иконка окна и WelcomeDialog.
- `tests/frame_clock_probe.py` — 100.01 Гц на дисплее 100 Гц, источник
  DWM/vsync; `FrameTween` 420 мс завершается за 420 мс.
- Каталог переводов: **434 строки × 22 языка**, пропусков нет
  (включая новые тайский и украинский).

## Проверка готовых exe

Тест запускался из обычной пользовательской среды Windows (вне файловой
песочницы DSH, которая запрещает PyInstaller создавать вложенные временные
папки). Использовались копии в `polaroid-review/package_test`; релизная
папка не загрязнялась.

### Одиночный exe

`PolaroidTool-2.0.0-windows-x64.exe`:

- процесс запустился, окно `Polaroid Tool` видимо;
- при первом запуске появилось окно «Добро пожаловать в Polaroid Tool»
  с иконкой в заголовке и четырьмя шагами инструкции;
- рядом с exe созданы `settings.json`, `custom_styles.json`,
  `polaroid_tool.log`; в логе — «Программа запущена», найдено 312 шрифтов;
- `onboarding_seen=false` до закрытия инструкции.

Скриншот: `screenshots/welcome_dialog_packaged.png`.

Примечание: exe собран с `--runtime-tmpdir=.` и распаковывает `_MEI…`
рядом с собой; папка с exe должна быть доступна для записи.

### Консольный exe

`PolaroidToolCLI-2.0.0.exe`:

- `--version` → `2.0.0`, код 0;
- `--cli --input sample-1.jpg --output … --formats jpg,pdf --quiet` →
  код 0, `ok=true`, созданы `01_sample-1.jpg` и `cards.pdf` (1 страница),
  `failed=[]`.

### Portable ZIP

`PolaroidTool-Portable-2.0.0.zip` распакован в чистую папку:

- в корне: `PolaroidTool.exe`, `PolaroidToolCLI.exe`, `_internal/`,
  README, CHANGELOG, LICENSE, THIRD_PARTY_NOTICES, START_HERE_RU.txt;
- пользовательских `settings.json`, `custom_styles.json`, логов и кэшей
  в архиве нет (чистые шаблоны лежат внутри `_internal`);
- после запуска видны оба окна — основное и приветственная инструкция;
- рядом созданы пользовательские файлы, лог содержит «Программа запущена»;
- `PolaroidToolCLI.exe --version` → `2.0.0`.

### Установщик

`PolaroidTool-Setup-2.0.0.exe` собран Inno Setup 6.7.4 (ISCC):

- компиляция без ошибок; внутри 458 файлов приложения + `PolaroidToolCLI.exe`;
- поддерживаются русский, английский и украинский языки мастера;
- установка per-user по умолчанию в `%LocalAppData%\Programs\PolaroidTool`,
  без прав администратора; ярлык в «Пуск» всегда, на рабочем столе —
  задача `desktopicon` (отмечена по умолчанию), ассоциации `.ptproj` /
  `.ptpack` — необязательная задача;
- в тесте `/VERYSILENT` установщик успешно распаковал и записал все
  **458 файлов** в изолированную папку.

**Ограничение проверки:** в среде агента DSH запись в `Start Menu`,
`Desktop` и `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall`
запрещена токену процесса (`Access denied`), поэтому установщик после
копирования файлов вернул код 4 и откатил установку. Шаги создания ярлыков,
записи ключа деинсталляции и удаления через «Программы и компоненты»
не удалось наблюдать в этой среде; они используют стандартные механизмы
Inno Setup и должны выполняться под обычной учётной записью Windows.
Перед публикацией рекомендуется один раз запустить установщик вручную
на обычном рабочем столе.

### Подпись

Все exe имеют статус `NotSigned` (нет коммерческого сертификата
Authenticode). Windows SmartScreen может показать «Неизвестный издатель».
Это не признак вредоносного ПО; сверяйте SHA-256. Для снятия предупреждения
нужен сертификат подписи кода, которого у проекта нет.

## Что ещё проверить вручную

- установить `PolaroidTool-Setup-2.0.0.exe` двойным кликом на обычном
  рабочем столе, убедиться в появлении ярлыков и удалить через
  «Программы и компоненты»;
- открыть `.ptproj` и `.ptpack` двойным кликом после включения ассоциаций;
- проверить физическую печать на EPSON L8050 / L3210 по
  `PRINT_CHECKLIST.md`.
