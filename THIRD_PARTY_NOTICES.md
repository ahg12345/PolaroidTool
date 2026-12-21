# Сторонние компоненты

Polaroid Tool использует следующие библиотеки и ресурсы:

- **Qt for Python / PySide6** — LGPLv3 / GPLv3 / коммерческая лицензия Qt.
  При распространении приложения проверьте обязанности LGPLv3
  (в частности, возможность замены библиотек и уведомления).
- **Pillow** — HPND License.
- **reportlab** — BSD-style license.
- **pillow-heif** — BSD-3-Clause (использует libheif/libde265/x265 и др.;
  см. лицензии компонентов внутри пакета).
- **OpenCV** (опционально) — Apache License 2.0.
- **Google Sans Flex** (`fonts/GoogleSansFlex-VariableFont_...ttf`) —
  SIL Open Font License 1.1 (проверьте происхождение файла перед
  публичным релизом).

Все названия Polaroid, Instax, ZINK, Kodak, Fujifilm, EPSON и других
брендов принадлежат их правообладателям. Проект не аффилирован с ними.

## Инструменты сборки (не входят в исходный код как библиотеки)

- **PyInstaller 6.22.3** — GPL-2.0-or-later с исключением для загрузчика
  (bootloader exception); используется для сборки exe.
- **Inno Setup 6.7.4** — компилятор установщиков; лицензия jrsoftware.org
  разрешает бесплатно распространять созданные установщики.
