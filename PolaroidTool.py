# -*- coding: utf-8 -*-
"""
Polaroid Tool — Glass (PySide6)

Установка:  pip install -r requirements.txt
Запуск:     python PolaroidTool.py

- Интерфейс в стиле «жидкого стекла»: матовые панели, фон из размытой фотографии,
  пружинные анимации (кнопки, переключатель, ползунки, смена формата кадра).
- Предпросмотр рисуется через Qt (без перерисовки в PIL на каждый кадр).
- Загрузка папки и экспорт идут параллельно в нескольких потоках.
- Шрифт интерфейса: системный шрифт с кириллицей; Google Sans из fonts —
  запасной для систем, где кириллического шрифта нет.
- PDF: размер страницы = размер кадра выбранного стиля, JPEG quality 100.
- fix.2026-12-19 (v1.6): кириллица и fallback шрифтов, ICC в PDF и предпросмотре,
  прозрачные PNG, HEIC/HEIF, перенос длинных слов, лимиты размеров.
- Надёжность: атомарная запись PDF, пропуск битых карточек, отмена при закрытии,
  Undo/Redo, Drag-and-Drop, сохранение шрифта и геометрии окна.
- Дизайн: согласованные disabled-состояния без фото, ровные подписи переключателей,
  выразительный пустой экран и подсказка подписи только при наведении.
- Кадры: единый FrameClock на DWM/vsync (или QTimer по refreshRate экрана),
  пружины и плавные переходы идут с реальной частотой монитора (30/60/100+ Гц).
"""

import io
import argparse
import base64
import ctypes
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import math
import random
import urllib.request
import time
import logging
import platform
import threading
import faulthandler
import tempfile
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path

_BOOT_DIR = str(Path(__file__).resolve().parent)
if _BOOT_DIR not in sys.path:
    sys.path.insert(0, _BOOT_DIR)
import polaroid_i18n as i18n
tr = i18n.translate

from PIL import (Image, ImageOps, ImageDraw, ImageFont, ImageFilter,
                 ImageEnhance, ImageChops)

from PySide6.QtCore import (Qt, QObject, QTimer, QPointF, QRectF, QSize,
                            Signal, QEasingCurve,
                            QRegularExpression, QUrl, QMarginsF, QSizeF,
                            QByteArray)
from PySide6.QtGui import (QPainter, QColor, QLinearGradient, QRadialGradient,
                           QPen, QBrush, QImage, QPixmap, QIcon, QFont,
                           QFontDatabase, QPainterPath,
                           QRegularExpressionValidator, QTransform,
                           QPalette, QAction, QActionGroup, QKeySequence,
                           QDesktopServices, QPageSize, QPageLayout)
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo, QPrintDialog
from PySide6.QtWidgets import (QDialog, QScrollArea, QFrame, QApplication, QWidget, QMainWindow, QLabel,
                               QLineEdit, QComboBox, QListWidget,
                               QListWidgetItem, QVBoxLayout, QHBoxLayout,
                               QGridLayout, QFileDialog, QMessageBox,
                               QAbstractButton, QSizePolicy, QListView,
                               QAbstractItemView, QInputDialog, QStackedWidget,
                               QCheckBox, QMenu)

try:
    from PIL import ImageCms
except ImportError:
    ImageCms = None

try:
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.lib.utils import ImageReader
except ImportError:
    pdf_canvas = None
    ImageReader = None

_HEIF_IMPORT_ERROR = None
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception as _heif_error:
    pillow_heif = None
    _HEIF_IMPORT_ERROR = _heif_error

MAX_IMAGE_PIXELS = 80_000_000      # ~80 Мп: защита от декомпрессионных «бомб»
MAX_STYLE_SIDE_MM = 400.0          # разумный предел для своего формата кадра
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

HEIF_SUPPORTED = pillow_heif is not None
SUPPORTED = {".jpg", ".jpeg", ".png", ".webp"}
if HEIF_SUPPORTED:
    SUPPORTED.update((".heic", ".heif"))
FILE_DIALOG_FILTER = "Изображения (" + " ".join(
    "*" + extension for extension in sorted(SUPPORTED)) + ")"
PREVIEW_SOURCE_SIZE = 1000
THUMB_PX = 112
BLEED_MM = 2.0     # вылет для кадров без рамки (стандарт 2 мм)

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    SCRIPT_DIR = Path(sys.executable).resolve().parent
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", SCRIPT_DIR))
else:
    SCRIPT_DIR = Path(__file__).resolve().parent
    RESOURCE_DIR = SCRIPT_DIR
FONTS_DIR = RESOURCE_DIR / "fonts"
LOG_FILE = SCRIPT_DIR / "polaroid_tool.log"
CUSTOM_FILE = SCRIPT_DIR / "custom_styles.json"
SETTINGS_FILE = SCRIPT_DIR / "settings.json"
AUTOSAVE_FILE = SCRIPT_DIR / ".autosave.ptproj"
STYLE_PRESETS_FILE = SCRIPT_DIR / "style_presets.json"
PROJECT_FILTER = "Проект Polaroid Tool (*.ptproj)"
PACK_FILTER = "Проект Polaroid Tool одним файлом (*.ptpack)"
PRESET_FILTER = "Пресеты оформления (*.ptpreset)"
APP_VERSION = "2.2.0"
SAMPLES_DIR = RESOURCE_DIR / "samples"
SAMPLES_URL = "https://picsum.photos/seed/{seed}/1200/1200"
SAMPLE_COUNT = 12
SAMPLE_PX_PER_MM = 4.0

logging.basicConfig(
    filename=str(LOG_FILE), filemode="w", level=logging.INFO,
    format="%(asctime)s | %(threadName)s | %(levelname)s | %(message)s",
    encoding="utf-8")
console = logging.StreamHandler()
console.setLevel(logging.ERROR)
console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
logging.getLogger().addHandler(console)
logger = logging.getLogger("PolaroidTool")
if _HEIF_IMPORT_ERROR is not None:
    logger.warning("HEIC/HEIF отключён: установите pillow-heif (%s)",
                   _HEIF_IMPORT_ERROR)

I18N_BINDINGS = []


def bind_i18n(obj, original_text):
    """Запоминает исходный текст, чтобы переключение языка было живым."""
    if isinstance(original_text, str) and original_text:
        I18N_BINDINGS.append((obj, original_text))
    return obj


def apply_registered_translations():
    alive = []
    for obj, original in I18N_BINDINGS:
        try:
            obj.setText(tr(original))
            alive.append((obj, original))
        except RuntimeError:
            pass
        except Exception:
            alive.append((obj, original))
    I18N_BINDINGS[:] = alive


def add_menu_tr(parent, text):
    menu = parent.addMenu(tr(text))
    bind_i18n(menu.menuAction(), text)
    return menu


@lru_cache(maxsize=1)
def app_icon():
    """Иконка приложения из ресурсов (ICO для Windows, PNG как fallback)."""
    for name in ("polaroid_tool.ico", "icon_256.png"):
        path = RESOURCE_DIR / "assets" / name
        if path.exists():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    return QIcon()


def set_windows_app_id():
    """Стабильный AppUserModelID: правильная группа и иконка в панели задач."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            f"PolaroidTool.{APP_VERSION}")
    except Exception:
        pass


def msg_information(parent, title, text, *args, **kwargs):
    return QMessageBox.information(parent, tr(title), tr(text), *args, **kwargs)


def msg_warning(parent, title, text, *args, **kwargs):
    return QMessageBox.warning(parent, tr(title), tr(text), *args, **kwargs)


def msg_critical(parent, title, text, *args, **kwargs):
    return QMessageBox.critical(parent, tr(title), tr(text), *args, **kwargs)


def msg_question(parent, title, text, *args, **kwargs):
    return QMessageBox.question(parent, tr(title), tr(text), *args, **kwargs)


def msg_about(parent, title, text):
    return QMessageBox.about(parent, tr(title), tr(text))


def dlg_get_text(parent, title, label, *args, **kwargs):
    return QInputDialog.getText(parent, tr(title), tr(label), *args, **kwargs)


def dlg_get_item(parent, title, label, items, *args, **kwargs):
    return QInputDialog.getItem(parent, tr(title), tr(label), items,
                                *args, **kwargs)


def dlg_get_int(parent, title, label, *args, **kwargs):
    return QInputDialog.getInt(parent, tr(title), tr(label), *args, **kwargs)


def dlg_get_double(parent, title, label, *args, **kwargs):
    return QInputDialog.getDouble(parent, tr(title), tr(label), *args, **kwargs)


try:
    _fault_file = open(SCRIPT_DIR / "polaroid_fault.log", "w")
    faulthandler.enable(file=_fault_file)
except Exception:
    pass


# ============================================================
# СТИЛИ КАДРА
# ============================================================

EXPORT_DPI = 300
PX_PER_MM_EXPORT = EXPORT_DPI / 25.4
EXPORT_DPI_CHOICES = (150, 300, 600)


def ask_export_dpi(parent, title):
    """Спрашивает разрешение карточки для экспорта в изображения."""
    labels = [tr("150 dpi — лёгкие файлы"),
              tr("300 dpi — стандарт"),
              tr("600 dpi — максимум для печати")]
    try:
        current = EXPORT_DPI_CHOICES.index(int(SETTINGS.get("export_dpi", 300)))
    except (ValueError, TypeError):
        current = 1
    choice, ok = dlg_get_item(parent, title, "Разрешение карточки (DPI):",
                              labels, current, False)
    if not ok:
        return None
    try:
        dpi = int(choice.split()[0])
    except (ValueError, IndexError):
        dpi = 300
    if dpi not in EXPORT_DPI_CHOICES:
        dpi = 300
    SETTINGS["export_dpi"] = dpi
    save_settings()
    return dpi

# (название, ширина, высота, слева, справа, сверху, снизу, фото ширина, фото высота) — мм
STYLES_RAW = """
Polaroid 600 / i-Type|88|107|4.5|4.5|4.5|23.5|79|79
Polaroid SX-70|88|107|4.5|4.5|4.5|23.5|79|79
Polaroid Go|53.9|66.6|3.95|3.95|4.9|14.7|46|47
Polaroid Spectra|103|102|6|6|6|22|91|74
Instax Mini|54|86|4|4|7.8|16.2|46|62
Instax Square|72|86|5|5|8|16|62|62
Instax Wide|108|86|4.5|4.5|8|16|99|62
Kodak Mini Shot 2 / Polaroid Hi-Print (без рамки)|54|86|0|0|0|0|54|86
Kodak Mini Shot 3 (без рамки)|76|76|0|0|0|0|76|76
Fujifilm FP-100C / Polaroid 100 (пачка)|83|108|5|5|5|8|73|95
Fujifilm FP-100C 4×5 (пачка)|100|130|5.5|5.5|5.5|6.5|89|118
Polaroid 4×5 (лист Type 52 / 55)|102|127|6|6|5|8|90|114
Polaroid 8×10 (цветной лист)|203|254|6.5|6.5|6.5|6.5|190|241
ZINK 2×3 (Zoemini, Sprocket, Printomatic)|51|76|0|0|0|0|51|76
ZINK 2.3×3.4 (HP Sprocket Select)|58|86|0|0|0|0|58|86
ZINK 3×4|76|102|0|0|0|0|76|102
"""

# Убраны из списка, потому что таких кадров нет у реальных плёнок
# (оставлены здесь, чтобы при желании вернуть):
UNUSED_STYLES_RAW = """
Instax Mini Square|54|54|4|4|4|4|46|46
Instax Mini Landscape|86|54|12|12|4|4|62|46
Instax Wide Landscape|86|108|12|12|4.5|4.5|62|99
Polaroid Classic Square|100|120|10|10|15|25|80|80
Polaroid Classic Portrait|100|120|10|10|10|10|80|100
Polaroid Classic Landscape|120|100|10|10|10|10|100|80
Polaroid Big Square|120|140|15|15|20|30|90|90
Polaroid Slim Portrait|80|120|10|10|15|15|60|90
Polaroid Slim Landscape|120|80|15|15|10|10|90|60
Polaroid Mini Square|70|70|8|8|8|8|54|54
Polaroid Mini Portrait|70|90|8|8|8|12|54|70
Polaroid Mini Landscape|90|70|10|10|8|8|70|54
"""


class FrameStyle:
    def __init__(self, name, w, h, left, right, top, bottom, pw, ph,
                 fixed=False):
        self.fixed = fixed
        self.name = name
        self.w, self.h = w, h
        self.left, self.right = left, right
        self.top, self.bottom = top, bottom
        self.pw, self.ph = pw, ph

    @property
    def label(self):
        return (f"{self.name}  ·  {fmt_mm(self.w)} × {fmt_mm(self.h)} "
                f"{unit_suffix()}")

    @property
    def aspect(self):
        return self.pw / self.ph

    @property
    def is_square(self):
        return abs(self.w - self.h) < 0.01

    @property
    def is_landscape(self):
        return self.w > self.h

    @property
    def borderless(self):
        return max(self.left, self.right, self.top, self.bottom) < 0.01

    @property
    def no_orientation(self):
        return self.is_square or self.fixed

    def oriented(self, landscape):
        """Возвращает стиль в нужной ориентации (поворот на 90°)."""
        if self.no_orientation or self.is_landscape == landscape:
            return self
        return FrameStyle(self.name, self.h, self.w, self.top, self.bottom,
                          self.left, self.right, self.ph, self.pw)


# ============================================================
# ЕДИНИЦЫ ИЗМЕРЕНИЯ И НАСТРОЙКИ
# ============================================================

# код: (подпись, миллиметров в единице, знаков после запятой, шаг стрелок)
UNITS = {
    "mm": ("мм", 1.0, 2, 0.5),
    "cm": ("см", 10.0, 3, 0.05),
    "in": ("дюйм", 25.4, 3, 0.02),
    "px": ("px", 25.4 / EXPORT_DPI, 0, 5),
    "pt": ("pt", 25.4 / 72, 1, 1),
}
UNIT = "mm"

SETTINGS = {"theme": "system", "unit": "mm", "bleed_mm": 2.0, "hints": True,
            "bleed_v": 0, "fx_thumb_photo": False, "print": {},
            "fx_params": {}, "fx_fav": [], "font": "",
            "window_geometry": "", "language": "ru",
            "recent_projects": [], "print_presets": {},
            "onboarding_seen": False, "export_dpi": 300}


def set_unit(code):
    global UNIT
    if code in UNITS:
        UNIT = code


def unit_suffix():
    return UNITS[UNIT][0]


def unit_factor():
    return UNITS[UNIT][1]


def unit_step():
    return UNITS[UNIT][3]


def fmt_mm(value):
    """Значение из мм в текущих единицах, без хвоста нулей."""
    digits = UNITS[UNIT][2]
    return f"{round(value / UNITS[UNIT][1], digits):g}"


def set_bleed(mm):
    global BLEED_MM
    BLEED_MM = max(0.0, float(mm))


def ensure_portable_data():
    """В упакованной версии создаёт рядом с exe начальные JSON-настройки."""
    if not FROZEN:
        return
    for name in ("settings.json", "custom_styles.json"):
        source = RESOURCE_DIR / name
        target = SCRIPT_DIR / name
        if source.exists() and not target.exists():
            try:
                shutil.copy2(source, target)
            except OSError:
                logger.warning("Не удалось создать пользовательский файл %s",
                               target)


def load_settings():
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            SETTINGS.update({k: data[k] for k in SETTINGS if k in data})
    except Exception:
        pass
    if SETTINGS["theme"] not in ("system", "light", "dark"):
        SETTINGS["theme"] = "system"
    if SETTINGS["unit"] not in UNITS:
        SETTINGS["unit"] = "mm"
    if not isinstance(SETTINGS["fx_params"], dict):
        SETTINGS["fx_params"] = {}
    if not isinstance(SETTINGS["fx_fav"], list):
        SETTINGS["fx_fav"] = []
    if not isinstance(SETTINGS.get("font"), str):
        SETTINGS["font"] = ""
    if not isinstance(SETTINGS.get("window_geometry"), str):
        SETTINGS["window_geometry"] = ""
    if not isinstance(SETTINGS.get("language"), str):
        SETTINGS["language"] = "ru"
    if not isinstance(SETTINGS.get("recent_projects"), list):
        SETTINGS["recent_projects"] = []
    if not isinstance(SETTINGS.get("print_presets"), dict):
        SETTINGS["print_presets"] = {}
    if not isinstance(SETTINGS.get("onboarding_seen"), bool):
        SETTINGS["onboarding_seen"] = False
    if SETTINGS.get("export_dpi") not in (150, 300, 600):
        SETTINGS["export_dpi"] = 300
    set_unit(SETTINGS["unit"])
    if not isinstance(SETTINGS["print"], dict):
        SETTINGS["print"] = {}
    if SETTINGS["bleed_v"] != 2:
        # раньше вылет по умолчанию был 3 мм; новый стандарт — 2 мм
        SETTINGS["bleed_mm"] = 2.0
        SETTINGS["bleed_v"] = 2
    try:
        set_bleed(SETTINGS["bleed_mm"])
    except Exception:
        set_bleed(2.0)


def save_settings():
    SETTINGS["bleed_mm"] = BLEED_MM
    try:
        SETTINGS_FILE.write_text(
            json.dumps(SETTINGS, ensure_ascii=False, indent=2),
            encoding="utf-8")
    except Exception:
        logger.exception("Не удалось сохранить настройки")


def sample_path(seed):
    return SAMPLES_DIR / f"sample-{seed}.jpg"


def load_samples():
    """Скачивает набор разных стоковых фото один раз и возвращает пути."""
    try:
        SAMPLES_DIR.mkdir(exist_ok=True)
    except OSError:
        pass
    paths = []
    for i in range(max(SAMPLE_COUNT, len(STYLES))):
        path = sample_path(i + 1)
        if not path.exists() or path.stat().st_size < 1024:
            url = SAMPLES_URL.format(seed=i + 1)
            try:
                with urllib.request.urlopen(url, timeout=20) as r:
                    path.write_bytes(r.read())
            except Exception:
                logger.exception("Не удалось скачать пример %s", url)
                continue
        paths.append(path)
    return paths


def photos_in_folder(base):
    """Фото из папки и её непосредственных подпапок (как в исходной версии)."""
    base = Path(base)
    found = []
    for current, directories, filenames in os.walk(base):
        if len(Path(current).relative_to(base).parts) >= 1:
            directories[:] = []
        for name in filenames:
            path = Path(current) / name
            if path.suffix.lower() in SUPPORTED:
                found.append(path)
    return sorted(found)


class ExamplesCanvas(QWidget):
    """Холст с карточками: колесо — масштаб, перетаскивание — сдвиг."""

    WORLD_PX_PER_MM = 4.0
    RENDER_PX_PER_MM = 8.0
    COLUMNS = 5
    MIN_SCALE = 0.1
    MAX_SCALE = 6.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.entries = []
        self.content = QRectF(0, 0, 1, 1)
        self.scale = 1.0
        self.offset = QPointF(0, 0)
        self._pan = None
        self._touched = False

    def set_entries(self, cards):
        """cards: список (QPixmap, FrameStyle). Карточки идут рядами,
        каждый ряд центрируется, расстояния между ними небольшие."""
        k = self.WORLD_PX_PER_MM
        self.entries = []
        if not cards:
            self.update()
            return

        gap_x, gap_y = 48.0, 30.0
        label_h = 84.0
        cols = min(self.COLUMNS, len(cards))
        rows = [cards[i:i + cols] for i in range(0, len(cards), cols)]

        row_widths = [sum(st.w * k for _, st in row) + gap_x * (len(row) - 1)
                      for row in rows]
        total_w = max(row_widths)

        y = 0.0
        for row, row_w in zip(rows, row_widths):
            max_h = max(st.h * k for _, st in row)
            x = (total_w - row_w) / 2
            for pixmap, st in row:
                cw, ch = st.w * k, st.h * k
                rect = QRectF(x, y + (max_h - ch) / 2, cw, ch)
                label_w = max(cw, 240.0)
                label = QRectF(x + cw / 2 - label_w / 2, rect.bottom() + 10,
                               label_w, label_h)
                self.entries.append((pixmap, rect, label, st))
                x += cw + gap_x
            y += max_h + label_h + gap_y

        self.content = QRectF(0, 0, total_w, y - gap_y)
        if self.width() > 100 and not self._touched:
            self.fit()
        self.update()

    def fit(self):
        """Вписывает все карточки в окно с небольшим запасом."""
        vw, vh = max(1, self.width()), max(1, self.height())
        margin = 48.0
        scale = min((vw - margin) / self.content.width(),
                    (vh - margin) / self.content.height())
        self.scale = max(self.MIN_SCALE, min(self.MAX_SCALE, scale))
        self.offset = QPointF(
            (vw - self.content.width() * self.scale) / 2,
            (vh - self.content.height() * self.scale) / 2)
        self.update()

    def resizeEvent(self, event):
        if not self._touched and self.entries:
            self.fit()
        super().resizeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), T.examples_bg)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.translate(self.offset)
        p.scale(self.scale, self.scale)

        name_font = QFont(self.font())
        name_font.setPixelSize(17)
        name_font.setBold(True)
        size_font = QFont(self.font())
        size_font.setPixelSize(15)

        for pixmap, rect, label, st in self.entries:
            p.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))
            flags = (Qt.AlignmentFlag.AlignHCenter.value
                     | Qt.AlignmentFlag.AlignTop.value
                     | Qt.TextFlag.TextWordWrap.value)
            p.setPen(T.examples_text)
            p.setFont(name_font)
            used = p.boundingRect(label, flags, st.name)
            p.drawText(label, flags, st.name)
            p.setFont(size_font)
            p.setPen(T.examples_text2)
            p.drawText(QRectF(label.x(), label.y() + used.height() + 4,
                              label.width(), 24), flags,
                       f"{fmt_mm(st.w)} × {fmt_mm(st.h)} {unit_suffix()}")
        p.end()

    def wheelEvent(self, event):
        old = self.scale
        step = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        new = max(self.MIN_SCALE, min(self.MAX_SCALE, old * step))
        if new == old:
            return
        pos = event.position()
        self.offset = QPointF(pos.x() - (pos.x() - self.offset.x()) * new / old,
                              pos.y() - (pos.y() - self.offset.y()) * new / old)
        self.scale = new
        self._touched = True
        self.update()

    def mousePressEvent(self, event):
        if event.button() in (Qt.MouseButton.LeftButton,
                              Qt.MouseButton.MiddleButton):
            self._touched = True
            self._pan = (event.position(), QPointF(self.offset))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._pan is None:
            return
        start, base = self._pan
        self.offset = base + (event.position() - start)
        self.update()

    def mouseReleaseEvent(self, event):
        self._pan = None
        self.unsetCursor()

    def mouseDoubleClickEvent(self, event):
        self._touched = False
        self.fit()


class ExamplesDialog(QDialog):
    """Окно с примерами: каждая карточка в своём формате и со своим фото."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Примеры")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(760, 520)
        self.resize(1000, 680)
        self.setStyleSheet(
            f"QDialog {{ background: {T.examples_bg.name()}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel("Примеры форматов")
        title.setStyleSheet(
            f"font-size: 17px; font-weight: 600; "
            f"color: {T.examples_text.name()}; background: transparent;")
        hint = QLabel("колесо — масштаб · перетаскивание — сдвиг · "
                      "двойной клик — вписать")
        hint.setStyleSheet(
            f"font-size: 12px; color: {T.examples_hint.name()}; "
            f"background: transparent;")
        head.addWidget(title)
        head.addSpacing(16)
        head.addWidget(hint)
        head.addStretch(1)
        self.shuffle_button = GlassButton("Перемешать")
        self.shuffle_button.setFixedWidth(130)
        self.close_button = GlassButton("Закрыть")
        self.close_button.setFixedWidth(110)
        head.addWidget(self.shuffle_button)
        head.addWidget(self.close_button)
        root.addLayout(head)

        self.canvas = ExamplesCanvas()
        root.addWidget(self.canvas, 1)

        self.shuffle_button.clicked.connect(self.shuffle)
        self.close_button.clicked.connect(self.accept)

        self.samples = load_samples()
        self.shuffle()

    def shuffle(self):
        """Каждому формату достаётся своё фото; порядок меняется случайно."""
        if not self.samples:
            self.canvas.set_entries([])
            return

        photos = list(self.samples)
        random.shuffle(photos)
        cards = []
        styles = [st for st in STYLES if "8×10" not in st.name]
        for index, style in enumerate(styles):
            photo = photos[index % len(photos)]
            cards.append((self.make_card(style, photo), style))
        self.canvas.set_entries(cards)

    def make_card(self, style, sample):
        """Карточка: рамка и фото в реальных пропорциях, без подписи."""
        k = ExamplesCanvas.RENDER_PX_PER_MM
        w = max(1, round(style.w * k))
        h = max(1, round(style.h * k))
        pw = max(1, round(style.pw * k))
        ph = max(1, round(style.ph * k))

        photo = aspect_crop(load_image(sample), style.aspect, 0, 0, 100)
        photo = photo.resize((pw, ph), Image.Resampling.LANCZOS)
        card = Image.new("RGB", (w, h), "white")
        card.paste(photo, (round(style.left * k), round(style.top * k)))

        buffer = io.BytesIO()
        card.save(buffer, format="PNG")
        return QPixmap.fromImage(QImage.fromData(buffer.getvalue()))


class WelcomeDialog(QDialog):
    """Первое знакомство: короткая инструкция в четыре шага."""

    PHOTOS = 2
    EXAMPLES = 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Добро пожаловать в Polaroid Tool"))
        self.setWindowIcon(app_icon())
        self.setModal(True)
        self.setMinimumWidth(760)
        self.setStyleSheet(
            f"QDialog {{ background: {T.css['dialog_bg']}; }}"
            f" QLabel {{ background: transparent; color: {T.css['text']}; }}")
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 26, 30, 24)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(16)
        icon_label = QLabel()
        pixmap = app_icon().pixmap(76, 76)
        if not pixmap.isNull():
            icon_label.setPixmap(pixmap)
            icon_label.setFixedSize(76, 76)
            head.addWidget(icon_label)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("Polaroid Tool " + APP_VERSION)
        title.setStyleSheet("font-size: 22px; font-weight: 700;")
        subtitle = QLabel(tr("Мастерская моментальных фотографий"))
        subtitle.setStyleSheet(
            f"font-size: 13px; color: {T.css['muted']};")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        head.addLayout(titles, 1)
        root.addLayout(head)

        intro = QLabel(tr("За минуту: четыре шага от снимка до готовой "
                          "карточки или печати."))
        intro.setWordWrap(True)
        intro.setStyleSheet("font-size: 13px; margin-top: 4px;")
        root.addWidget(intro)

        steps = [
            ("1. Добавьте фотографии",
             "Нажмите «+» или перетащите файлы и папку в окно. "
             "Поддерживаются JPG, PNG, WebP, HEIC и HEIF."),
            ("2. Выберите формат и кадр",
             "Сверху — Polaroid, Instax, ZINK или свой размер. "
             "В предпросмотре перетаскивайте снимок, меняйте масштаб "
             "колёсиком и поворачивайте кнопкой в углу."),
            ("3. Подпись и эффект",
             "Пишите подпись справа или примените шаблон. "
             "Кнопка «Оригинал» показывает снимок до эффекта."),
            ("4. Экспорт и печать",
             "Меню «Файл»: PDF, JPG/PNG/WebP, ZIP или печатный лист. "
             "Для принтера выберите L8050/L3210, бумагу и поля; "
             "«Сохранить пресет печати» запомнит настройки."),
        ]
        for step_title, step_body in steps:
            box = QWidget()
            col = QVBoxLayout(box)
            col.setContentsMargins(0, 2, 0, 2)
            col.setSpacing(1)
            heading = QLabel(tr(step_title))
            heading.setStyleSheet("font-size: 13px; font-weight: 650;")
            body = QLabel(tr(step_body))
            body.setWordWrap(True)
            body.setStyleSheet(
                f"font-size: 12px; color: {T.css['muted']};")
            col.addWidget(heading)
            col.addWidget(body)
            root.addWidget(box)

        tip = QLabel(tr("Совет: Ctrl+O — добавить фото, Ctrl+S — сохранить "
                        "проект, F1 — горячие клавиши. Примеры форматов — "
                        "«Помощь → Примеры»."))
        tip.setWordWrap(True)
        tip.setStyleSheet(
            f"background: {T.css['tip_bg']}; color: {T.css['tip_fg']}; "
            "border-radius: 9px; padding: 9px 12px; font-size: 12px;")
        root.addSpacing(2)
        root.addWidget(tip)
        root.addSpacing(4)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.btn_later = GlassButton("Начать работу")
        self.btn_examples = GlassButton("Загрузить примеры")
        self.btn_photos = GlassButton("Выбрать мои фотографии", primary=True)
        buttons.addWidget(self.btn_later)
        buttons.addWidget(self.btn_examples)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_photos)
        root.addLayout(buttons)
        self.btn_later.clicked.connect(lambda: self.done(QDialog.DialogCode.Accepted))
        self.btn_examples.clicked.connect(lambda: self.done(self.EXAMPLES))
        self.btn_photos.clicked.connect(lambda: self.done(self.PHOTOS))


def load_styles():
    styles = []
    for line in STYLES_RAW.strip().splitlines():
        parts = line.split("|")
        styles.append(FrameStyle(parts[0], *map(float, parts[1:])))
    return styles


STYLES = load_styles()


def load_saved_styles(path=None):
    try:
        data = json.loads((path or CUSTOM_FILE).read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []

    styles = []
    for entry in data:
        try:
            w, h = float(entry["w"]), float(entry["h"])
            left, right = float(entry["left"]), float(entry["right"])
            top, bottom = float(entry["top"]), float(entry["bottom"])
            if not style_values_valid(w, h, left, right, top, bottom):
                raise ValueError("Недопустимые размеры или поля стиля")
            styles.append(FrameStyle(
                str(entry["name"]), w, h, left, right, top, bottom,
                round(w - left - right, 3), round(h - top - bottom, 3)))
        except Exception:
            logger.exception("Некорректный сохранённый стиль: %s", entry)
    return styles


def style_values_valid(w, h, left, right, top, bottom):
    """Проверяет геометрию пользовательского кадра (в миллиметрах)."""
    values = (w, h, left, right, top, bottom)
    if not all(math.isfinite(value) for value in values):
        return False
    if not (0 < w <= MAX_STYLE_SIDE_MM and 0 < h <= MAX_STYLE_SIDE_MM):
        return False
    if min(left, right, top, bottom) < 0:
        return False
    return w - left - right >= 5 and h - top - bottom >= 5


def write_saved_styles(styles, path=None):
    data = [{"name": st.name, "w": st.w, "h": st.h, "left": st.left,
             "right": st.right, "top": st.top, "bottom": st.bottom}
            for st in styles]
    try:
        (path or CUSTOM_FILE).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        logger.exception("Не удалось сохранить свои стили")


def default_layout(style):
    """Подпись по центру нижнего поля; размер зависит от формата."""
    if style.bottom >= 8:
        y = (style.top + style.ph + style.bottom / 2) / style.h
        size = max(0.03, min(0.08, style.bottom * 0.35 / style.w))
    else:
        # узкое или нулевое нижнее поле: подпись внутри фото у нижнего края
        y = 1 - 6.0 / style.h
        size = 0.05
    return (0.5, round(y, 4), round(size, 3))


DEFAULT_LAYOUT = default_layout(STYLES[0])



# ============================================================
# ШРИФТЫ
# ============================================================

FONT_EXTENSIONS = {".ttf", ".otf", ".ttc"}


def font_directories():
    system = platform.system()
    if system == "Windows":
        windir = os.environ.get("WINDIR", "C:/Windows")
        local = os.environ.get("LOCALAPPDATA", "")
        dirs = [Path(windir) / "Fonts"]
        if local:
            dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    elif system == "Darwin":
        dirs = [Path("/Library/Fonts"), Path("/System/Library/Fonts"),
                Path.home() / "Library" / "Fonts"]
    else:
        dirs = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"),
                Path.home() / ".fonts",
                Path.home() / ".local" / "share" / "fonts"]
    dirs.append(FONTS_DIR)
    return dirs


def discover_fonts():
    """Возвращает словарь {название шрифта: путь к файлу}."""
    fonts = {}

    if platform.system() == "Windows":
        try:
            import winreg
            windir = os.environ.get("WINDIR", "C:/Windows")
            sub = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
            for hive in (winreg.HKEY_LOCAL_MACHINE,
                         winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, sub) as key:
                        index = 0
                        while True:
                            try:
                                name, value, _ = winreg.EnumValue(key, index)
                            except OSError:
                                break
                            index += 1
                            path = Path(str(value))
                            if not path.is_absolute():
                                path = Path(windir) / "Fonts" / path
                            if path.suffix.lower() not in FONT_EXTENSIONS:
                                continue
                            clean = re.sub(
                                r"\s*\((TrueType|OpenType|All res)\)\s*$",
                                "", name)
                            if path.is_file():
                                fonts.setdefault(clean, str(path))
                except OSError:
                    continue
        except Exception:
            logger.exception("Ошибка чтения шрифтов из реестра")

    for directory in font_directories():
        if not directory.is_dir():
            continue
        if platform.system() == "Windows" and directory != FONTS_DIR:
            continue
        try:
            for path in directory.rglob("*"):
                if path.suffix.lower() not in FONT_EXTENSIONS:
                    continue
                try:
                    family, style = ImageFont.truetype(
                        str(path), 12).getname()
                    name = family if style in ("Regular", "Normal", "") \
                        else f"{family} {style}"
                except Exception:
                    continue
                fonts.setdefault(name, str(path))
        except Exception:
            logger.exception("Ошибка чтения каталога шрифтов: %s", directory)

    return dict(sorted(fonts.items(), key=lambda item: item[0].lower()))


DEFAULT_FONT_SAMPLE = "Фотография и подпись, Ёё 2026"
_MISSING_GLYPH_PROBE = "\U0010FFFF"
CAPTION_FALLBACK_FONT = ""


@lru_cache(maxsize=512)
def font_supports_text(path, text):
    """True, если шрифт содержит глифы для всех непробельных символов text.

    Pillow не умеет автоматически подставлять другой шрифт для пропущенных
    символов, поэтому проверяем маску каждого символа: у отсутствующего глифа
    она совпадает с маской заведомо отсутствующего кодового пункта.
    """
    try:
        font = ImageFont.truetype(str(path), 24)
        missing = font.getmask(_MISSING_GLYPH_PROBE, mode="L")
        missing_signature = (missing.size, bytes(missing))
        for char in dict.fromkeys(text):
            if char.isspace():
                continue
            mask = font.getmask(char, mode="L")
            if (mask.size, bytes(mask)) == missing_signature:
                return False
        return True
    except Exception:
        return False


def caption_font_path(text, font_path):
    """Выбирает выбранный шрифт, а при пропуске глифов — запасной."""
    if font_path and font_supports_text(font_path, text):
        return font_path
    fallback = CAPTION_FALLBACK_FONT
    if fallback and font_supports_text(fallback, text):
        return fallback
    return font_path


def pick_default_font(fonts, required_text=DEFAULT_FONT_SAMPLE):
    preferences = ["google sans", "google sans flex", "segoe ui", "arial",
                   "dejavu sans", "helvetica"]
    bad_style = r"bold|italic|light|black|semi|medium|thin|code|mono|display"
    preferred = []
    for wanted in preferences:
        matches = [n for n in fonts if n.lower().startswith(wanted)]
        regular = [n for n in matches if not re.search(bad_style, n.lower())]
        pool = regular or matches
        preferred.extend(sorted(pool, key=lambda name: (len(name),
                                                         name.lower())))

    # Сначала — любимые семейства, но только если в них есть все нужные глифы.
    # Встроенный Google Sans Flex не содержит кириллицу, поэтому для русского
    # интерфейса и подписей автоматически выбирается Segoe UI / Arial / иной
    # подходящий системный шрифт.
    seen = set()
    for name in preferred:
        if name in seen:
            continue
        seen.add(name)
        if font_supports_text(fonts[name], required_text):
            return name

    regular_all = [n for n in fonts if not re.search(bad_style, n.lower())]
    for name in (sorted(regular_all, key=lambda n: (len(n), n.lower()))
                 + sorted(fonts, key=lambda n: (len(n), n.lower()))):
        if name in seen:
            continue
        seen.add(name)
        if font_supports_text(fonts[name], required_text):
            return name

    # Если подходящего шрифта в системе нет — сохраняем старое поведение.
    if preferred:
        return preferred[0]
    return next(iter(fonts), "")


@lru_cache(maxsize=64)
def get_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        try:
            return ImageFont.load_default(size)
        except Exception:
            return ImageFont.load_default()




# ============================================================
# ОБРАБОТКА ФОТО
# ============================================================

def to_rgb_on_white(image):
    """Переводит изображение в RGB, накладывая прозрачность на белый фон."""
    info = image.info.copy()
    has_alpha = (image.mode in ("RGBA", "LA", "PA")
                 or "transparency" in info)
    if has_alpha:
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        result = Image.alpha_composite(background, rgba).convert("RGB")
    elif image.mode == "RGB":
        result = image
    else:
        result = image.convert("RGB")
    result.info = info
    return result


def _ensure_safe_image_size(image):
    """Не даёт декодировать заведомо огромные изображения."""
    width, height = image.size
    if width <= 0 or height <= 0:
        raise ValueError("Некорректный размер изображения")
    if width * height > MAX_IMAGE_PIXELS:
        raise ValueError(
            f"Изображение {width} × {height} слишком большое "
            f"({width * height / 1_000_000:.1f} Мп; "
            f"максимум {MAX_IMAGE_PIXELS / 1_000_000:.0f} Мп)")


def load_image(path):
    with Image.open(path) as source:
        _ensure_safe_image_size(source)
        source.load()
        image = ImageOps.exif_transpose(source)
        return photo_to_srgb(to_rgb_on_white(image))


def load_reduced(path, max_side):
    with Image.open(path) as source:
        _ensure_safe_image_size(source)
        if source.format == "JPEG":
            source.draft("RGB", (max_side, max_side))
        source.load()
        image = ImageOps.exif_transpose(source)
        image = photo_to_srgb(to_rgb_on_white(image))
        image.thumbnail((max_side, max_side), Image.Resampling.BILINEAR)
        return image


def crop_rect(size, aspect, horizontal=0, vertical=0, zoom=100):
    """Прямоугольник кадрирования (left, top, width, height), float."""
    width, height = size

    if width / height > aspect:
        crop_h = height
        crop_w = height * aspect
    else:
        crop_w = width
        crop_h = width / aspect

    factor = max(1.0, zoom / 100.0)
    crop_w /= factor
    crop_h /= factor

    available_x = max(0, width - crop_w)
    available_y = max(0, height - crop_h)

    center_x = width / 2 + available_x * horizontal / 200
    center_y = height / 2 + available_y * vertical / 200

    left = max(0, min(width - crop_w, center_x - crop_w / 2))
    top = max(0, min(height - crop_h, center_y - crop_h / 2))

    return left, top, crop_w, crop_h


def trim_crop_rect(size, pw, ph, bleed, horizontal=0, vertical=0, zoom=100):
    """Область снимка, которая окажется внутри обреза (left, top, w, h).

    Для кадров с вылетом снимок строится сразу на всём листе (обрез плюс
    вылет со всех сторон), поэтому вылет — настоящие пиксели фотографии,
    а не растянутый край. Обрез — центральная часть этой области."""
    if bleed <= 0:
        return crop_rect(size, pw / ph, horizontal, vertical, zoom)
    left, top, full_w, _ = crop_rect(
        size, (pw + 2 * bleed) / (ph + 2 * bleed), horizontal, vertical, zoom)
    px = full_w / (pw + 2 * bleed)          # пикселей снимка на 1 мм
    return left + bleed * px, top + bleed * px, pw * px, ph * px


def aspect_crop(image, aspect, horizontal=0, vertical=0, zoom=100):
    left, top, crop_w, crop_h = crop_rect(image.size, aspect, horizontal,
                                          vertical, zoom)
    return image.crop((int(left), int(top), int(left + crop_w),
                       int(top + crop_h)))


def _ellipsize_line(line, font, max_width, force=False):
    """Обрезает строку по ширине и ставит многоточие."""
    if not force and font.getlength(line) <= max_width:
        return line
    base = line.rstrip()
    if font.getlength(base + "...") > max_width:
        while base and font.getlength(base.rstrip() + "...") > max_width:
            base = base[:-1]
    return base.rstrip() + "..."


def _split_word_for_width(word, font, max_width):
    """Разбивает слишком длинное слово на части, влезающие в max_width."""
    if font.getlength(word) <= max_width:
        return [word]
    pieces = []
    start, length = 0, len(word)
    while start < length:
        low, high, best = start + 1, length, start + 1
        while low <= high:
            mid = (low + high) // 2
            if font.getlength(word[start:mid]) <= max_width:
                best = mid
                low = mid + 1
            else:
                high = mid - 1
        pieces.append(word[start:best])
        start = best
    return pieces


def fit_text(text, font, max_width, max_lines):
    if max_lines <= 0:
        return []
    max_width = max(1.0, float(max_width))
    tokens = []
    for word in text.split():
        tokens.extend(_split_word_for_width(word, font, max_width))

    lines = []
    current = ""
    for token in tokens:
        candidate = (current + " " + token).strip()
        if not current or font.getlength(candidate) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = token
    if current:
        lines.append(current)

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _ellipsize_line(lines[-1], font, max_width, force=True)
    elif lines and font.getlength(lines[-1]) > max_width:
        # Единственный символ шире строки (крайний случай) — тоже обрезаем.
        lines[-1] = _ellipsize_line(lines[-1], font, max_width, force=True)
    return lines


def center_of_interest(image):
    small = image.copy()
    small.thumbnail((100, 100), Image.Resampling.BILINEAR)
    gray = small.convert("L")
    width, height = gray.size
    pixels = gray.load()

    total = sum_x = sum_y = 0.0

    for y in range(height):
        for x in range(width):
            weight = pixels[x, y] / 255.0
            total += weight
            sum_x += x * weight
            sum_y += y * weight

    if total <= 0:
        return 0, 0

    cx = sum_x / total / width
    cy = sum_y / total / height

    return (max(-100, min(100, round((cx - 0.5) * 200))),
            max(-100, min(100, round((cy - 0.5) * 200))))


@lru_cache(maxsize=1)
def _face_cascade():
    """OpenCV Haar-каскад, если установлен opencv-python-headless."""
    try:
        import cv2
        path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(str(path))
        return cv2, cascade if not cascade.empty() else None
    except Exception:
        return None


def detect_face_center(image):
    """Возвращает (h, v) для кадрирования по центру самого крупного лица."""
    loaded = _face_cascade()
    if not loaded or loaded[1] is None:
        return None
    cv2, cascade = loaded
    try:
        import numpy as np
        rgb = np.asarray(image.convert("RGB"))
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.1,
                                         minNeighbors=5, minSize=(32, 32))
        if len(faces) == 0:
            return None
        x, y, w, h = max(faces, key=lambda box: int(box[2]) * int(box[3]))
        cx = (x + w / 2) / image.width
        cy = (y + h / 2) / image.height
        return (max(-100, min(100, round((cx - 0.5) * 200))),
                max(-100, min(100, round((cy - 0.5) * 200))))
    except Exception:
        logger.exception("Ошибка детектора лиц")
        return None


# ============================================================
# ЭКСПОРТ PDF
# ============================================================



# ============================================================
# ПОДПИСЬ И ЭКСПОРТ
# ============================================================

def render_caption(text, font_path, font_px, max_width):
    """Подпись как RGBA-картинка (одинаково для предпросмотра и PDF)."""
    font_px = max(8, int(font_px))
    font_path = caption_font_path(text, font_path)
    font = get_font(font_path, font_px)
    lines = fit_text(text, font, max_width, 3)
    if not lines:
        return None

    line_height = round(font_px * 1.25)
    widths = [font.getlength(line) for line in lines]
    width = int(math.ceil(max(widths))) + 2
    image = Image.new("RGBA", (width, line_height * len(lines)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    y = 0
    for line, line_width in zip(lines, widths):
        draw.text(((width - line_width) / 2, y), line,
                  fill=(55, 55, 55, 255), font=font)
        y += line_height

    return image


def rotate_pil(image, turns):
    """Поворот по часовой стрелке на turns * 90°."""
    turns %= 4
    if turns == 1:
        return image.transpose(Image.Transpose.ROTATE_270)
    if turns == 2:
        return image.transpose(Image.Transpose.ROTATE_180)
    if turns == 3:
        return image.transpose(Image.Transpose.ROTATE_90)
    return image


def load_for_export(path, style, settings, photo_w, rot=0):
    """Читает оригинал; для больших JPEG использует draft (быстрее)."""
    with Image.open(path) as image:
        _ensure_safe_image_size(image)
        if image.format == "JPEG":
            full_w, full_h = image.size
            orientation = image.getexif().get(274, 1)
            ow, oh = ((full_h, full_w) if orientation in (5, 6, 7, 8)
                      else (full_w, full_h))
            if rot % 2:
                ow, oh = oh, ow
            bleed = BLEED_MM if style.borderless else 0.0
            _, _, crop_w, _ = crop_rect(
                (ow, oh), (style.pw + 2 * bleed) / (style.ph + 2 * bleed),
                *settings)
            scale = min(1.0, photo_w / max(1.0, crop_w))
            if scale < 0.5:
                image.draft("RGB", (max(1, math.ceil(full_w * scale)),
                                    max(1, math.ceil(full_h * scale))))
        image.load()
        image = ImageOps.exif_transpose(image)
        return rotate_pil(to_rgb_on_white(image), rot)


def page_dims(style):
    """Размер листа в мм и вылет: для кадров без рамки добавляется вылет."""
    bleed = BLEED_MM if style.borderless else 0.0
    return style.w + 2 * bleed, style.h + 2 * bleed, bleed


def render_card_image(job, font_path):
    path = job["path"]
    style = job["style"]
    settings = job["settings"]
    k = job.get("ppmm") or PX_PER_MM_EXPORT      # для печати и предпросмотра

    page_w_mm, page_h_mm, bleed = page_dims(style)
    card_w = max(1, round(page_w_mm * k))
    card_h = max(1, round(page_h_mm * k))
    photo_w = max(1, round((style.pw + 2 * bleed) * k))
    photo_h = max(1, round((style.ph + 2 * bleed) * k))

    source = load_for_export(path, style, settings, photo_w,
                             job.get("rot", 0))

    # с вылетом снимок заполняет весь лист (обрез + вылет), то есть вылет —
    # продолжение самой фотографии; композиция внутри обреза совпадает
    # с предпросмотром (см. trim_crop_rect)
    photo = aspect_crop(
        source, (style.pw + 2 * bleed) / (style.ph + 2 * bleed), *settings)
    if job.get("to_srgb"):
        photo = photo_to_srgb(photo)
    photo = photo.resize((photo_w, photo_h), Image.Resampling.LANCZOS)

    effect = job.get("effect")
    if effect:
        photo = apply_effect(photo, effect["params"], effect["tone"])
    photo = apply_adjustments(photo, job.get("adjust"))

    card = Image.new("RGB", (card_w, card_h), "white")
    card.paste(photo, (round(style.left * k), round(style.top * k)))

    caption = job["caption"].strip()
    if caption and font_path:
        layout = job["layout"]
        trim_w = round(style.w * k)
        trim_h = round(style.h * k)
        offset = round(bleed * k)
        image = render_caption(caption, font_path,
                               round(trim_w * layout[2]), trim_w * 0.92)
        if image is not None:
            card.paste(image, (round(offset + layout[0] * trim_w
                                     - image.width / 2),
                               round(offset + layout[1] * trim_h
                                     - image.height / 2)), image)

    mark = str(job.get("watermark") or "").strip()
    if mark and font_path:
        font_px = max(10, round(style.w * k * 0.035))
        max_width = style.w * k * 0.75
        while font_px > 6 and get_font(font_path, font_px).getlength(mark) > max_width:
            font_px -= 1
        mark_font = get_font(font_path, font_px)
        bbox = mark_font.getbbox(mark)
        stroke = max(1, round(font_px * 0.04))
        text_w = bbox[2] - bbox[0] + 2 * stroke
        text_h = bbox[3] - bbox[1] + 2 * stroke
        margin = max(2, round(style.w * k * 0.035))
        offset = round(bleed * k)
        area_w, area_h = round(style.w * k), round(style.h * k)
        pos = normalize_watermark_position(job.get("watermark_position"))
        if pos == "center":
            x = offset + (area_w - text_w) // 2
            y = offset + (area_h - text_h) // 2
        else:
            vertical, horizontal = pos[0], pos[1]
            if horizontal == "l":
                x = offset + margin
            elif horizontal == "c":
                x = offset + (area_w - text_w) // 2
            else:
                x = offset + area_w - margin - text_w
            if vertical == "t":
                y = offset + margin
            else:
                y = offset + area_h - margin - text_h
        alpha = watermark_alpha(job.get("watermark_opacity"))
        overlay = Image.new("RGBA", card.size, (0, 0, 0, 0))
        ImageDraw.Draw(overlay).text(
            (x + stroke - bbox[0], y + stroke - bbox[1]), mark,
            font=mark_font, fill=(45, 45, 45, alpha), stroke_width=stroke,
            stroke_fill=(255, 255, 255, int(alpha * 0.8)))
        card = Image.alpha_composite(card.convert("RGBA"), overlay).convert("RGB")

    return card


def render_card_jpeg(job, font_path):
    # В PDF карточка всегда сохраняется как sRGB-JPEG без встроенного профиля,
    # поэтому встроенный ICC исходника обязан быть преобразован заранее.
    card = render_card_image(dict(job, to_srgb=True), font_path)
    buffer = io.BytesIO()
    card.save(buffer, format="JPEG", quality=100, subsampling=0)
    return buffer.getvalue()


def export_pdf(jobs, font_path, output_path, cancel_event, on_progress):
    """Параллельно рендерит карточки и атомарно пишет PDF.

    Ошибочная карточка пропускается (её описание попадает в failed), а не
    отменяет весь пакет. Готовый файл появляется только после успешной записи:
    данные сначала пишутся во временный файл рядом и затем заменяют целевой.
    Возвращает {"size_mb", "pages", "failed"}.
    """
    if pdf_canvas is None:
        raise RuntimeError("Не установлена библиотека reportlab.")
    if not jobs:
        raise ValueError("Список карточек для экспорта пуст.")
    if cancel_event.is_set():
        raise InterruptedError()

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    workers = max(2, min(6, os.cpu_count() or 2))
    window = workers * 2
    total = len(jobs)
    failed = []
    written = 0
    pending = deque()
    submitted = 0

    fd, temp_name = tempfile.mkstemp(prefix=".polaroid_export_",
                                     suffix=".tmp", dir=str(output.parent))
    os.close(fd)
    completed = False
    try:
        w0, h0, _ = page_dims(jobs[0]["style"])
        with open(temp_name, "wb") as handle:
            pdf = pdf_canvas.Canvas(
                handle, pagesize=(w0 * 72 / 25.4, h0 * 72 / 25.4),
                pageCompression=1)
            pdf.setTitle("Polaroid Cards")
            pdf.setAuthor("Polaroid Tool")

            with ThreadPoolExecutor(max_workers=workers) as pool:
                def submit_one():
                    nonlocal submitted
                    index = submitted
                    pending.append((index, pool.submit(
                        render_card_jpeg, jobs[index], font_path)))
                    submitted += 1

                while submitted < min(window, total):
                    submit_one()

                for position in range(total):
                    if cancel_event.is_set():
                        for _, future in pending:
                            future.cancel()
                        raise InterruptedError()

                    job_index, future = pending.popleft()
                    try:
                        data = future.result()
                    except Exception as error:
                        failed.append({
                            "index": job_index,
                            "path": str(jobs[job_index].get("path", "")),
                            "error": str(error),
                        })
                        logger.warning("Пропущена карточка %s: %s",
                                       jobs[job_index].get("path"), error)
                        if submitted < total:
                            submit_one()
                        on_progress(position + 1, total)
                        continue

                    if submitted < total:
                        submit_one()

                    page_w_mm, page_h_mm, bleed = page_dims(
                        jobs[job_index]["style"])
                    page_w = page_w_mm * 72 / 25.4
                    page_h = page_h_mm * 72 / 25.4
                    pdf.setPageSize((page_w, page_h))
                    pdf.drawImage(ImageReader(io.BytesIO(data)), 0, 0,
                                  width=page_w, height=page_h)
                    inset = bleed * 72 / 25.4
                    pdf.setBleedBox((0, 0, page_w, page_h))
                    pdf.setTrimBox((inset, inset, page_w - inset,
                                    page_h - inset))
                    pdf.showPage()
                    written += 1
                    on_progress(position + 1, total)

                if cancel_event.is_set():
                    raise InterruptedError()
                if not written:
                    detail = failed[0]["error"] if failed else "нет данных"
                    raise RuntimeError(
                        f"Не удалось подготовить ни одной карточки: {detail}")
            pdf.save()

        os.replace(temp_name, output)
        completed = True
    finally:
        if not completed:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
            except OSError:
                logger.exception("Не удалось удалить временный файл %s",
                                 temp_name)

    return {"size_mb": output.stat().st_size / (1024 * 1024),
            "pages": written, "failed": failed}


# ============================================================
# РАСШИРЕННЫЙ ЭКСПОРТ, ШАБЛОНЫ, ПРЕСЕТЫ
# ============================================================

EXPORT_FORMATS = {"jpg": ("JPEG", ".jpg"), "png": ("PNG", ".png"),
                  "webp": ("WebP", ".webp")}
SHEET_PAPERS = {"A4": (210.0, 297.0), "A3": (297.0, 420.0),
                "A5": (148.0, 210.0), "10×15": (100.0, 150.0),
                "13×18": (130.0, 180.0), "Letter": (215.9, 279.4)}


def normalize_export_format(fmt):
    fmt = (fmt or "jpg").lower().lstrip(".")
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"Формат {fmt!r} не поддерживается (jpg, png, webp).")
    return fmt


@lru_cache(maxsize=1)
def _srgb_profile():
    """Один общий sRGB-профиль вместо создания при каждом экспорте."""
    if ImageCms is None:
        return None
    try:
        return ImageCms.createProfile("sRGB")
    except Exception:
        return None


@lru_cache(maxsize=1)
def _srgb_icc_bytes():
    if ImageCms is None:
        return None
    try:
        return ImageCms.ImageCmsProfile(_srgb_profile()).tobytes()
    except Exception:
        return None


def save_image_atomic(image, path, fmt="jpg", quality=100):
    """Атомарно сохраняет PIL-карточку в JPEG/PNG/WebP со встроенным sRGB."""
    fmt = normalize_export_format(fmt)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pil_fmt, _ = EXPORT_FORMATS[fmt]
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}.",
                                     suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    try:
        kwargs = {}
        icc = _srgb_icc_bytes()
        if icc:
            kwargs["icc_profile"] = icc
        if fmt == "jpg":
            kwargs.update(quality=max(1, min(100, int(quality))),
                          subsampling=0, optimize=True)
        elif fmt == "png":
            kwargs.update(compress_level=6)
        else:
            kwargs.update(quality=max(1, min(100, int(quality))), method=4)
        rgb.save(temp_name, format=pil_fmt, **kwargs)
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return path


def exif_info(path):
    """Основные EXIF-поля; пустые значения, если метаданных нет."""
    result = {"date": "", "camera": "", "model": ""}
    try:
        from PIL import ExifTags
        with Image.open(path) as image:
            exif = image.getexif()
            make = str(exif.get(271, "") or "").strip()
            model = str(exif.get(272, "") or "").strip()
            result["camera"] = make
            result["model"] = model
            raw = ""
            try:
                ifd = exif.get_ifd(ExifTags.IFD.Exif)
                raw = ifd.get(36867) or ifd.get(36868) or ""
            except Exception:
                raw = ""
            raw = raw or exif.get(306, "") or ""
            if raw:
                try:
                    parsed = datetime.datetime.strptime(
                        str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
                    result["date"] = parsed.strftime("%d.%m.%Y")
                except Exception:
                    result["date"] = str(raw).strip()
    except Exception:
        pass
    return result


def exif_date_text(path):
    return exif_info(path).get("date", "")


def expand_template(template, index, total, path, today=None, exif_date=None):
    """Подставляет {index}, {total}, {filename}, {stem}, {date}, {exif_date}."""
    p = Path(str(path))
    values = {
        "index": int(index), "total": int(total),
        "filename": p.name, "stem": p.stem, "ext": p.suffix.lstrip("."),
        "date": (today or datetime.date.today()).strftime("%d.%m.%Y"),
        "exif_date": exif_date or "",
    }
    return (template or "").format_map(values)


def sanitize_filename(name, fallback="card"):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip(" .")
    name = re.sub(r"\s+", " ", name)
    return (name[:120].rstrip(" .") or fallback)


def render_card_to_path(job, font_path, path, fmt=None, quality=100):
    fmt = normalize_export_format(fmt or Path(path).suffix)
    card = render_card_image(dict(job, to_srgb=True), font_path)
    return save_image_atomic(card, path, fmt, quality)


def export_image_batch(jobs, font_path, out_dir, fmt="jpg",
                       template="{index:02d}_{stem}", quality=100,
                       cancel_event=None, on_progress=None, on_failed=None):
    """Пакетно сохраняет карточки в JPG/PNG/WebP; ошибки не валят пакет."""
    fmt = normalize_export_format(fmt)
    _, ext = EXPORT_FORMATS[fmt]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    total = len(jobs)
    paths, used = [], set()
    for index, job in enumerate(jobs, 1):
        date_text = exif_date_text(job["path"]) if "{exif_date" in template else ""
        stem = sanitize_filename(
            expand_template(template, index, total, job["path"],
                            exif_date=date_text),
            f"card_{index:02d}")
        candidate = stem
        suffix_no = 2
        while candidate.lower() in used:
            candidate = f"{stem}_{suffix_no}"
            suffix_no += 1
        used.add(candidate.lower())
        paths.append(out_dir / (candidate + ext))

    written, failed = [], []
    cancel_event = cancel_event or threading.Event()
    workers = max(2, min(4, os.cpu_count() or 2))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(render_card_to_path, job, font_path, paths[index],
                        fmt, quality): index
            for index, job in enumerate(jobs)
        }
        for done, future in enumerate(as_completed(futures), 1):
            if cancel_event.is_set():
                for pending in futures:
                    pending.cancel()
                raise InterruptedError()
            index = futures[future]
            try:
                written.append(str(future.result()))
            except Exception as error:
                item = {"index": index,
                        "path": str(jobs[index]["path"]),
                        "error": str(error)}
                failed.append(item)
                logger.warning("Пропущена карточка %s: %s",
                               jobs[index]["path"], error)
                if on_failed:
                    on_failed(item)
            if on_progress:
                on_progress(done, total)
    return {"written": written, "failed": failed}


def export_images_zip(jobs, font_path, zip_path, fmt="jpg",
                      template="{index:02d}_{stem}", quality=100,
                      cancel_event=None, on_progress=None):
    """Упаковывает пакет изображений в ZIP (атомарно, с manifest.json)."""
    fmt = normalize_export_format(fmt)
    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    # Не используем tempfile.mkdtemp: в Python 3.15 на Windows он создаёт
    # каталог с урезанными правами, куда рабочий процесс не может писать.
    temp_dir = zip_path.parent / (
        f".polaroid_zip_{os.getpid()}_{random.randrange(1 << 30):08x}")
    temp_dir.mkdir(parents=True, exist_ok=False)
    temp_zip = zip_path.with_name(
        f".{zip_path.name}.{os.getpid()}.tmp")
    try:
        result = export_image_batch(
            jobs, font_path, temp_dir, fmt, template, quality,
            cancel_event, on_progress)
        if not result["written"]:
            raise RuntimeError("Не удалось сохранить ни одной карточки.")
        files = sorted(temp_dir.iterdir())
        with zipfile.ZipFile(temp_zip, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=6) as archive:
            for file in files:
                archive.write(file, file.name)
            archive.writestr(
                "manifest.json", json.dumps({
                    "app": "Polaroid Tool", "version": APP_VERSION,
                    "format": fmt, "dpi": int(round(
                        jobs[0].get("ppmm", PX_PER_MM_EXPORT) * 25.4)),
                    "files": [f.name for f in files],
                }, ensure_ascii=False, indent=2))
        os.replace(temp_zip, zip_path)
        return {"zip": str(zip_path), "files": result["written"],
                "failed": result["failed"],
                "size_mb": zip_path.stat().st_size / (1024 * 1024)}
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        try:
            if temp_zip.exists():
                temp_zip.unlink()
        except OSError:
            pass


def iter_sheet_pages(jobs, font_path, paper="A4", copies=1, gap=0.0,
                     margin=0.0, off_x=0.0, off_y=0.0, rotate=False,
                     marks=False, dpi=300, cancel_event=None, on_progress=None):
    """Генерирует готовые печатные листы (PIL) по одному."""
    if paper not in SHEET_PAPERS:
        raise ValueError(f"Неизвестный лист {paper!r}.")
    copies = max(1, int(copies))
    dpi = max(72, min(1200, int(dpi)))
    sheet_w, sheet_h = SHEET_PAPERS[paper]
    entries = [job for job in jobs for _ in range(copies)]
    specs = make_sheet_specs(entries, sheet_w, sheet_h, gap, margin,
                             off_x, off_y, rotate)
    total = len(specs)
    cache = {}
    for index, spec in enumerate(specs):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError()
        cards = []
        for job in spec["jobs"]:
            key = id(job)
            if key not in cache:
                cache[key] = render_card_image(
                    dict(job, ppmm=dpi / 25.4, to_srgb=True), font_path)
            bleed = BLEED_MM if job["style"].borderless else 0.0
            cards.append((cache[key], bleed))
        sheet = compose_sheet(cards, spec["plan"], dpi, marks, dpi)
        if on_progress:
            on_progress(index + 1, total)
        yield sheet, spec, total


def export_sheets(jobs, font_path, output_path, fmt="pdf", paper="A4",
                  copies=1, gap=0.0, margin=0.0, marks=False, rotate=False,
                  dpi=300, cancel_event=None, on_progress=None):
    """Экспортирует многоформатные печатные листы в PDF или изображения."""
    fmt = (fmt or "pdf").lower().lstrip(".")
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    pages_iter = iter_sheet_pages(
        jobs, font_path, paper, copies, gap, margin, 0.0, 0.0, rotate,
        marks, dpi, cancel_event, on_progress)
    if fmt == "pdf":
        if pdf_canvas is None:
            raise RuntimeError("Не установлена библиотека reportlab.")
        sheet_w, sheet_h = SHEET_PAPERS[paper]
        page_w, page_h = sheet_w * 72 / 25.4, sheet_h * 72 / 25.4
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{output.stem}.", suffix=".tmp", dir=str(output.parent))
        os.close(fd)
        completed = False
        try:
            with open(temp_name, "wb") as handle:
                pdf = pdf_canvas.Canvas(handle, pagesize=(page_w, page_h),
                                        pageCompression=1)
                pdf.setTitle("Polaroid Print Sheets")
                pdf.setAuthor("Polaroid Tool")
                count = 0
                for sheet, spec, total in pages_iter:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError()
                    buf = io.BytesIO()
                    sheet.save(buf, format="JPEG", quality=95, subsampling=0)
                    buf.seek(0)
                    if count:
                        pdf.showPage()
                    pdf.drawImage(ImageReader(buf), 0, 0,
                                  width=page_w, height=page_h)
                    count += 1
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError()
                pdf.save()
            os.replace(temp_name, output)
            completed = True
            return {"path": str(output), "pages": count,
                    "size_mb": output.stat().st_size / (1024 * 1024)}
        finally:
            if not completed:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
    fmt = normalize_export_format(fmt)
    _, ext = EXPORT_FORMATS[fmt]
    base = output.with_suffix("")
    paths = []
    for sheet, spec, total in pages_iter:
        path = base.with_name(f"{base.name}_sheet_{len(paths) + 1:02d}{ext}")
        save_image_atomic(sheet, path, fmt, quality=96)
        paths.append(str(path))
    return {"paths": paths, "pages": len(paths)}


BUILTIN_STYLE_PRESETS = [
    {"name": "Polaroid 600 Classic", "style": {"kind": "builtin",
     "name": "Polaroid 600 / i-Type"}, "effect_id": "polaroid600"},
    {"name": "SX-70 Warm Dream", "style": {"kind": "builtin",
     "name": "Polaroid SX-70"}, "effect_id": "sx70"},
    {"name": "Instax Mini Bright", "style": {"kind": "builtin",
     "name": "Instax Mini"}, "effect_id": "mini"},
    {"name": "Instax Square Clean", "style": {"kind": "builtin",
     "name": "Instax Square"}, "effect_id": "square"},
    {"name": "Instax Wide Air", "style": {"kind": "builtin",
     "name": "Instax Wide"}, "effect_id": "wide"},
    {"name": "Polaroid Noir", "style": {"kind": "builtin",
     "name": "Polaroid 600 / i-Type"}, "effect_id": "polaroid_bw"},
    {"name": "Clean White Frame", "style": {"kind": "builtin",
     "name": "Polaroid 600 / i-Type"}, "effect_id": None},
]


def load_style_presets():
    presets = {p["name"]: dict(p) for p in BUILTIN_STYLE_PRESETS}
    try:
        data = json.loads(STYLE_PRESETS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict) and entry.get("name"):
                    presets[str(entry["name"])] = entry
    except Exception:
        pass
    return presets


def save_style_presets(presets):
    user_presets = [dict(p) for name, p in presets.items()
                    if name not in {b["name"] for b in BUILTIN_STYLE_PRESETS}]
    write_text_atomic(STYLE_PRESETS_FILE, json.dumps(
        user_presets, ensure_ascii=False, indent=2))


def write_text_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp, path)
    except Exception:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


# ============================================================
# ЗАГРУЗКА ФОТО
# ============================================================

def pil_to_qimage(image):
    if image.mode != "RGB":
        image = image.convert("RGB")
    data = image.tobytes("raw", "RGB")
    return QImage(data, image.width, image.height, image.width * 3,
                  QImage.Format.Format_RGB888).copy()


def pil_rgba_to_qimage(image):
    data = image.tobytes("raw", "RGBA")
    return QImage(data, image.width, image.height, image.width * 4,
                  QImage.Format.Format_RGBA8888).copy()


def load_payload(path):
    """Фоновая задача: предпросмотр, миниатюра, фон, центр интереса."""
    image = load_reduced(path, PREVIEW_SOURCE_SIZE)

    thumb = ImageOps.fit(image, (THUMB_PX, THUMB_PX),
                         Image.Resampling.BILINEAR)

    back = image.copy()
    back.thumbnail((64, 64), Image.Resampling.BILINEAR)
    back = back.filter(ImageFilter.GaussianBlur(2))
    back = ImageOps.grayscale(back).convert("RGB")
    back = ImageEnhance.Contrast(back).enhance(0.8)
    back = ImageEnhance.Brightness(back).enhance(1.12)

    return {
        "src": pil_to_qimage(image),
        "thumb": pil_to_qimage(thumb),
        "back": pil_to_qimage(back),
        "auto": center_of_interest(image),
        "landscape": image.width > image.height,
    }


# ============================================================
# ЭФФЕКТЫ МОМЕНТАЛЬНОЙ ПЕЧАТИ
# ============================================================

# (ключ, название, минимум, максимум, нейтральное значение)
FX_KEYS = (
    ("strength", "Сила эффекта (прозрачность)", 0, 100, 100),
    ("brightness", "Яркость", -50, 50, 0),
    ("contrast", "Контраст", -50, 50, 0),
    ("saturation", "Насыщенность", -100, 100, 0),
    ("warmth", "Тепло (холодный ↔ тёплый)", -50, 50, 0),
    ("tint", "Оттенок (зелёный ↔ пурпурный)", -50, 50, 0),
    ("fade", "Выцветание чёрного", 0, 100, 0),
    ("softness", "Мягкость", 0, 100, 0),
    ("grain", "Зерно", 0, 100, 0),
    ("vignette", "Виньетка", 0, 100, 0),
)
FX_NEUTRAL = {key: neutral for key, _, _, _, neutral in FX_KEYS}

# Ручная цветокоррекция конкретного фото (не зависит от выбранного эффекта).
ADJUST_DEFAULTS = {"brightness": 0, "contrast": 0,
                   "saturation": 0, "warmth": 0}


def normalize_adjust(values):
    out = dict(ADJUST_DEFAULTS)
    if isinstance(values, dict):
        for key in out:
            try:
                out[key] = max(-100, min(100, int(values.get(key, 0))))
            except (TypeError, ValueError):
                out[key] = 0
    return out


def adjust_is_default(values):
    return all(v == 0 for v in normalize_adjust(values).values())


def apply_adjustments(image, values):
    """Яркость/контраст/насыщенность/тепло в диапазоне -100…+100."""
    adjust = normalize_adjust(values)
    if adjust_is_default(adjust):
        return image
    out = image if image.mode == "RGB" else image.convert("RGB")
    if adjust["brightness"]:
        out = ImageEnhance.Brightness(out).enhance(
            max(0.0, 1 + adjust["brightness"] / 100))
    if adjust["contrast"]:
        out = ImageEnhance.Contrast(out).enhance(
            max(0.0, 1 + adjust["contrast"] / 100))
    if adjust["saturation"]:
        out = ImageEnhance.Color(out).enhance(
            max(0.0, 1 + adjust["saturation"] / 100))
    warm = adjust["warmth"]
    if warm:
        red_gain = 1 + warm * 0.0018
        blue_gain = 1 - warm * 0.0018
        r, g, b = out.split()
        r = r.point([min(255, round(i * red_gain)) for i in range(256)])
        b = b.point([min(255, round(i * blue_gain)) for i in range(256)])
        out = Image.merge("RGB", (r, g, b))
    return out


# Готовые цветовые сценарии для одного клика в меню «Правка».
COLOR_LOOKS = (
    ("Без изменений", {"brightness": 0, "contrast": 0,
                        "saturation": 0, "warmth": 0}),
    ("Яркие цвета", {"brightness": 5, "contrast": 12,
                      "saturation": 22, "warmth": 4}),
    ("Тёплый вечер", {"brightness": 4, "contrast": 4,
                       "saturation": 8, "warmth": 30}),
    ("Прохладный день", {"brightness": 3, "contrast": 6,
                         "saturation": 4, "warmth": -26}),
    ("Мягкий портрет", {"brightness": 8, "contrast": -12,
                         "saturation": -6, "warmth": 8}),
    ("Чёрно-белое", {"brightness": 4, "contrast": 16,
                      "saturation": -100, "warmth": 0}),
    ("Кино", {"brightness": -4, "contrast": 22,
               "saturation": -12, "warmth": 12}),
)

WATERMARK_POSITIONS = (("br", "Справа внизу"), ("bc", "По центру внизу"),
                       ("bl", "Слева внизу"), ("tr", "Справа вверху"),
                       ("tc", "По центру вверху"), ("tl", "Слева вверху"),
                       ("center", "По центру"))
WATERMARK_POSITION_CODES = tuple(code for code, _ in WATERMARK_POSITIONS)
WATERMARK_OPACITY_DEFAULT = 53


def normalize_watermark_position(code):
    return code if code in WATERMARK_POSITION_CODES else "br"


def normalize_watermark_opacity(value):
    try:
        return max(25, min(100, int(value)))
    except (TypeError, ValueError):
        return WATERMARK_OPACITY_DEFAULT


def watermark_alpha(opacity):
    return round(255 * normalize_watermark_opacity(opacity) / 100)


def _fx(name, tone=(1.0, 1.0, 1.0), **params):
    return {"name": name, "tone": tone, "params": params}


# Характер каждой плёнки: Polaroid — тёплые тона, мягкий контраст, приподнятые
# чёрные, зелёные тени и розовые света; SX-70 — тёплее, голубые тени;
# Instax — ярче, чище, контрастнее и прохладнее; ZINK — тусклее, с лёгким
# пурпурным оттенком.
EFFECTS = {
    "polaroid600": _fx("Polaroid 600 / i-Type", (0.97, 1.03, 0.99),
                       brightness=4, contrast=-8, saturation=-10, warmth=12,
                       tint=3, fade=24, softness=14, grain=22, vignette=30),
    "sx70": _fx("Polaroid SX-70", (0.95, 0.99, 1.07),
                brightness=6, contrast=-12, saturation=-18, warmth=22,
                tint=4, fade=34, softness=24, grain=18, vignette=24),
    "go": _fx("Polaroid Go", (1.0, 1.0, 1.0),
              brightness=3, contrast=4, saturation=6, warmth=4,
              fade=8, softness=6, grain=10, vignette=14),
    "spectra": _fx("Polaroid Spectra", (1.0, 0.99, 1.02),
                   brightness=2, contrast=-3, saturation=-4, warmth=7,
                   tint=2, fade=16, softness=10, grain=14, vignette=18),
    "polaroid_bw": _fx("Polaroid Ч/Б", (1.0, 0.99, 0.96),
                       brightness=2, contrast=10, saturation=-100, warmth=8,
                       fade=20, softness=12, grain=30, vignette=28),
    "fp100": _fx("Fujifilm FP-100C", (0.97, 1.0, 1.02),
                 contrast=8, saturation=4, warmth=-5, tint=-2, fade=14,
                 softness=6, grain=12, vignette=16),
    "mini": _fx("Instax Mini", (0.98, 1.0, 1.02),
                brightness=6, contrast=14, saturation=14, warmth=-6, tint=-8,
                fade=6, softness=6, grain=12, vignette=24),
    "square": _fx("Instax Square", (0.99, 1.0, 1.01),
                  brightness=5, contrast=10, saturation=10, warmth=-3,
                  tint=-5, fade=8, softness=8, grain=12, vignette=20),
    "wide": _fx("Instax Wide", (0.98, 1.0, 1.02),
                brightness=5, contrast=12, saturation=12, warmth=-4, tint=-6,
                fade=6, softness=6, grain=12, vignette=22),
    "instax_bw": _fx("Instax Monochrome", (1.0, 1.0, 1.0),
                     brightness=3, contrast=16, saturation=-100, fade=6,
                     softness=6, grain=16, vignette=24),
    "kodak": _fx("Kodak Mini Shot", (1.02, 1.0, 0.98),
                 brightness=3, contrast=2, saturation=8, warmth=6, tint=2,
                 fade=10, softness=4, grain=8, vignette=8),
    "zink": _fx("ZINK", (1.04, 0.98, 1.02),
                contrast=-8, saturation=-16, warmth=8, tint=8, fade=18,
                softness=12, grain=16, vignette=6),
}


EFFECT_SHORT = {
    "polaroid600": "Polaroid 600", "sx70": "SX-70", "go": "Polaroid Go",
    "spectra": "Spectra", "polaroid_bw": "Polaroid Ч/Б", "fp100": "FP-100C",
    "mini": "Instax Mini", "square": "Instax Square", "wide": "Instax Wide",
    "instax_bw": "Instax Ч/Б", "kodak": "Kodak", "zink": "ZINK",
}


def test_card(size=96):
    """Нейтральная тестовая карточка для плиток: светлый верх, серая полоса
    с цветными образцами и чёрный низ. На ней сразу видно, что делает
    эффект: оттенок белого, поднятый чёрный, цвета, виньетка, зерно."""
    k = size / 96
    image = Image.new("RGB", (size, size), (226, 226, 224))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 68 * k, size, size), fill=(20, 20, 22))
    draw.rectangle((0, 42 * k, size, 68 * k), fill=(128, 128, 128))
    swatches = ((205, 52, 46), (228, 172, 142), (64, 150, 76), (52, 92, 190))
    for i, color in enumerate(swatches):
        x = (5.5 + i * 22) * k
        draw.rectangle((x, 46 * k, x + 19 * k, 64 * k), fill=color)
    return image


def effect_default_params(eid):
    params = dict(FX_NEUTRAL)
    params.update(EFFECTS[eid]["params"])
    return params


def effect_params(eid):
    """Параметры эффекта: заводские значения плюс правки пользователя."""
    params = effect_default_params(eid)
    saved = SETTINGS["fx_params"].get(eid, {})
    for key, _, low, high, _ in FX_KEYS:
        if key in saved:
            try:
                params[key] = max(low, min(high, int(saved[key])))
            except (TypeError, ValueError):
                pass
    return params


def fx_color(image, params, tone=(1.0, 1.0, 1.0)):
    """Цветовая часть эффекта: насыщенность, кривые, тепло, выцветание,
    мягкость и зерно. Виньетка накладывается отдельно."""
    strength = params["strength"] / 100
    base = image.convert("RGB")
    if strength <= 0:
        return base

    out = base
    if params["saturation"]:
        out = ImageEnhance.Color(out).enhance(
            max(0.0, 1 + params["saturation"] / 100))

    shift = params["brightness"] * 0.004
    gain = 1 + params["contrast"] * 0.01
    warm, tint = params["warmth"], params["tint"]
    mult = (1 + warm * 0.004 + tint * 0.0015,
            1 - tint * 0.003,
            1 - warm * 0.004 + tint * 0.0015)
    lift = params["fade"] * 0.0014

    table = []
    for channel in range(3):
        for i in range(256):
            x = i / 255 + shift
            x = (x - 0.5) * gain + 0.5
            x *= mult[channel]
            if lift:
                x = x * (1 - lift * 0.6) + lift * tone[channel]
            table.append(max(0, min(255, round(x * 255))))
    out = out.point(table)

    if params["softness"]:
        radius = max(out.size) / 1000 * (1 + params["softness"] / 25)
        blurred = out.filter(ImageFilter.GaussianBlur(radius))
        out = Image.blend(out, blurred, min(0.65, params["softness"] * 0.007))

    if params["grain"]:
        width, height = out.size
        grain_w = min(width, 900)
        grain_h = max(1, round(height * grain_w / width))
        noise = Image.effect_noise((grain_w, grain_h), params["grain"] * 0.28)
        if noise.size != out.size:
            noise = noise.resize(out.size, Image.Resampling.BICUBIC)
        noise = Image.merge("RGB", (noise, noise, noise))
        out = ImageChops.add(out, noise, 1.0, -128)

    if strength < 1:
        out = Image.blend(base, out, strength)
    return out


def fx_vignette(image, params):
    """Затемнение углов (для экспорта; в предпросмотре рисует Qt)."""
    amount = params["vignette"] / 100 * params["strength"] / 100
    if amount <= 0:
        return image
    try:
        width, height = image.size
        grad = Image.radial_gradient("L")
        grad = grad.resize((round(width * 1.41421), round(height * 1.41421)),
                           Image.Resampling.BILINEAR)
        left = (grad.width - width) // 2
        top = (grad.height - height) // 2
        grad = grad.crop((left, top, left + width, top + height))
        table = [round(255 * (1 - max(0.0, (i / 255 - 0.45) / 0.55)
                              * 0.75 * amount)) for i in range(256)]
        shade = grad.point(table)
        return ImageChops.multiply(image.convert("RGB"),
                                   Image.merge("RGB", (shade, shade, shade)))
    except Exception:
        logger.exception("Не удалось добавить виньетку")
        return image


def apply_effect(image, params, tone):
    return fx_vignette(fx_color(image, params, tone), params)


# ============================================================
# ПЕЧАТЬ: ЦВЕТ (ICC), РАСКЛАДКА НА ЛИСТЕ
# ============================================================

INTENT_NAMES = ("Перцептивный", "Относительный колориметрический",
                "Насыщенность", "Абсолютный колориметрический")
COMMON_PAPERS = (("10×15 см", 100.0, 150.0), ("13×18 см", 130.0, 180.0),
                 ("A6", 105.0, 148.0), ("A5", 148.0, 210.0),
                 ("A4", 210.0, 297.0), ("Letter", 215.9, 279.4))
PRINT_DPIS = (300, 600, 720, 1200)
MAX_SHEET_PIXELS = 90_000_000
MAX_SHEET_AREA_MM2 = 2_000_000.0   # ~2 м²: выше риск нехватки памяти
CUT_MARK_MM = 3.0
PREVIEW_PX_PER_MM = 3.0

PRINT_DEFAULTS = {
    "printer": "", "paper": "", "landscape": False, "custom_w": 100.0,
    "custom_h": 150.0, "copies": 1, "margin": 0.0, "gap": 0.0,
    "off_x": 0.0, "off_y": 0.0, "rotate": False, "marks": False, "dpi": 600,
    "color_mode": "printer", "device": "", "proof": "", "intent": 1,
    "bpc": True, "driver_dialog": False, "borderless": False,
    "overscan": 0.0, "reverse": False, "what": 0, "range_from": 1,
    "range_to": 9999, "media": None, "quality": None, "gray": False,
    "devmodes": {},
}


def icc_directories():
    dirs = [SCRIPT_DIR / "profiles"]
    if sys.platform.startswith("win"):
        windir = Path(os.environ.get("WINDIR", "C:/Windows"))
        dirs.append(windir / "System32" / "spool" / "drivers" / "color")
    elif sys.platform == "darwin":
        dirs += [Path("/Library/ColorSync/Profiles"),
                 Path.home() / "Library" / "ColorSync" / "Profiles",
                 Path("/System/Library/ColorSync/Profiles")]
    else:
        dirs += [Path("/usr/share/color/icc"), Path.home() / ".color" / "icc",
                 Path.home() / ".local" / "share" / "icc"]
    return dirs


def profile_info(path):
    """(название, цветовое пространство) или None, если не профиль."""
    if ImageCms is None:
        return None
    try:
        profile = ImageCms.getOpenProfile(str(path))
        space = str(profile.profile.xcolor_space).strip().upper()
        title = (ImageCms.getProfileDescription(profile) or "").strip()
        return (title or Path(path).stem), space
    except Exception:
        return None


_PROFILE_CACHE = []


def list_icc_profiles(refresh=False):
    """Список [(название, путь, пространство)] из системных папок."""
    if _PROFILE_CACHE and not refresh:
        return list(_PROFILE_CACHE)
    found = []
    seen = set()
    for folder in icc_directories():
        try:
            files = sorted(folder.iterdir())
        except Exception:
            continue
        for path in files:
            if path.suffix.lower() not in (".icc", ".icm") or path in seen:
                continue
            seen.add(path)
            info = profile_info(path)
            if info:
                found.append((info[0], str(path), info[1]))
    found.sort(key=lambda item: item[0].lower())
    _PROFILE_CACHE[:] = found
    return list(found)


def photo_to_srgb(image):
    """Переводит снимок со встроенным профилем (Adobe RGB и т. п.) в sRGB."""
    icc = image.info.get("icc_profile")
    if not icc or ImageCms is None:
        return image
    try:
        source = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        return ImageCms.profileToProfile(
            image.convert("RGB"), source, _srgb_profile(),
            renderingIntent=1, outputMode="RGB")
    except Exception:
        logger.exception("Не удалось перевести фото в sRGB")
        return image


def color_manage(image, device_path, proof_path, intent, bpc):
    """sRGB -> профиль принтера и бумаги. Если задан профиль имитации
    (например, FOGRA39), сначала моделируется печать на нём (софт-проба)."""
    if not device_path and not proof_path:
        return image
    if ImageCms is None:
        raise RuntimeError("В Pillow нет модуля ImageCms (littlecms).")

    srgb = _srgb_profile()
    flags = 0x2000 if bpc else 0                  # компенсация чёрной точки
    image = image.convert("RGB")

    if device_path:
        info = profile_info(device_path)
        if info is None or info[1] != "RGB":
            raise RuntimeError(
                "Профиль принтера должен быть RGB. CMYK-профиль "
                "(например, FOGRA39) выберите в поле «Имитация».")
        output = ImageCms.getOpenProfile(device_path)
    else:
        output = srgb

    if proof_path:
        proof = ImageCms.getOpenProfile(proof_path)
        transform = ImageCms.buildProofTransform(
            srgb, output, proof, "RGB", "RGB", int(intent), 1,
            flags | 0x4000)                       # SOFTPROOFING
    else:
        transform = ImageCms.buildTransform(
            srgb, output, "RGB", "RGB", int(intent), flags)
    return ImageCms.applyTransform(image, transform)


def _norm_margins(margin):
    if isinstance(margin, (int, float)):
        return (float(margin),) * 4
    left, top, right, bottom = margin
    return float(left), float(top), float(right), float(bottom)


def plan_sheet(sheet_w, sheet_h, card_w, card_h, gap=0.0, margin=0.0,
               off_x=0.0, off_y=0.0, allow_rotate=False):
    """Раскладка карточек на листе: сетка по центру печатаемой области
    плюс сдвиг в мм. margin — число или (лево, верх, право, низ).
    При gap = 0 соседние карточки стыкуются, и один рез делит две рамки."""
    ml, mt, mr, mb = _norm_margins(margin)
    avail_w = sheet_w - ml - mr
    avail_h = sheet_h - mt - mb

    def fit(w, h):
        if w <= 0 or h <= 0:
            return 0, 0
        cols = int((avail_w + gap + 1e-6) // (w + gap))
        rows = int((avail_h + gap + 1e-6) // (h + gap))
        return max(0, cols), max(0, rows)

    cols, rows = fit(card_w, card_h)
    best = (cols * rows, False, cols, rows, card_w, card_h)
    if allow_rotate:
        c2, r2 = fit(card_h, card_w)
        if c2 * r2 > best[0]:
            best = (c2 * r2, True, c2, r2, card_h, card_w)
    count, rotated, cols, rows, w, h = best
    grid_w = cols * w + max(0, cols - 1) * gap
    grid_h = rows * h + max(0, rows - 1) * gap
    x0 = ml + (avail_w - grid_w) / 2 + off_x
    y0 = mt + (avail_h - grid_h) / 2 + off_y
    positions = [(x0 + c * (w + gap), y0 + r * (h + gap))
                 for r in range(rows) for c in range(cols)]
    return {"count": count, "rotated": rotated, "cols": cols, "rows": rows,
            "w": w, "h": h, "gap": gap, "x0": x0, "y0": y0,
            "grid_w": grid_w, "grid_h": grid_h, "positions": positions,
            "sheet": (sheet_w, sheet_h),
            "printable": (ml, mt, sheet_w - mr, sheet_h - mb)}


def make_sheet_specs(entries, sheet_w, sheet_h, gap, margin, off_x, off_y,
                     rotate):
    """Раскладывает карточки по листам без рисования.
    entries — задачи в порядке печати (с копиями). Кадры разного размера
    идут отдельными листами. Возвращает [{'plan', 'jobs'}]."""
    order = []
    for job in entries:
        size = (round(job["style"].w, 2), round(job["style"].h, 2))
        if size not in order:
            order.append(size)
    specs = []
    for size in order:
        group = [j for j in entries
                 if (round(j["style"].w, 2), round(j["style"].h, 2)) == size]
        plan = plan_sheet(sheet_w, sheet_h, size[0], size[1], gap, margin,
                          off_x, off_y, rotate)
        if not plan["count"]:
            raise ValueError(
                f"Карточка {fmt_mm(size[0])} × {fmt_mm(size[1])} "
                f"{unit_suffix()} не помещается на лист.")
        for start in range(0, len(group), plan["count"]):
            specs.append({"plan": plan,
                          "jobs": group[start:start + plan["count"]]})
    return specs


def cut_lines(plan):
    """Линии реза в мм: (xs, ys) по краям карточек сетки."""
    xs, ys = set(), set()
    for x, y in plan["positions"]:
        xs.update((round(x, 3), round(x + plan["w"], 3)))
        ys.update((round(y, 3), round(y + plan["h"], 3)))
    return sorted(xs), sorted(ys)


def compose_sheet(cards, plan, dpi, marks=False, card_dpi=None):
    """Собирает лист: cards — [(PIL-карточка, вылет мм)]. Вылет заходит
    на соседей только там, где между карточками есть зазор."""
    sheet_w, sheet_h = plan["sheet"]
    dpm = dpi / 25.4
    sheet = Image.new("RGB", (round(sheet_w * dpm), round(sheet_h * dpm)),
                      "white")
    scale = dpi / (card_dpi or EXPORT_DPI)

    for (card, bleed), (x, y) in zip(cards, plan["positions"]):
        img = card
        if abs(scale - 1.0) > 0.001:
            img = img.resize((max(1, round(card.width * scale)),
                              max(1, round(card.height * scale))),
                             Image.Resampling.LANCZOS)
        b_px = bleed * dpm
        extra = max(0.0, min(bleed, plan["gap"] / 2))   # вылет, что помещается
        e_px = extra * dpm
        img = img.crop((round(b_px - e_px), round(b_px - e_px),
                        round(img.width - b_px + e_px),
                        round(img.height - b_px + e_px)))
        if plan["rotated"]:
            img = img.rotate(90, expand=True)
        sheet.paste(img, (round((x - extra) * dpm), round((y - extra) * dpm)))

    if marks and plan["positions"]:
        draw = ImageDraw.Draw(sheet)
        width = max(1, round(0.15 * dpm))
        xs, ys = cut_lines(plan)
        top = plan["y0"]
        bottom = plan["y0"] + plan["grid_h"]
        left = plan["x0"]
        right = plan["x0"] + plan["grid_w"]
        gap_mm, length = 1.0, CUT_MARK_MM
        for x in xs:
            for y0, y1 in ((top - gap_mm - length, top - gap_mm),
                           (bottom + gap_mm, bottom + gap_mm + length)):
                draw.line([(x * dpm, y0 * dpm), (x * dpm, y1 * dpm)],
                          fill=(0, 0, 0), width=width)
        for y in ys:
            for x0, x1 in ((left - gap_mm - length, left - gap_mm),
                           (right + gap_mm, right + gap_mm + length)):
                draw.line([(x0 * dpm, y * dpm), (x1 * dpm, y * dpm)],
                          fill=(0, 0, 0), width=width)
    return sheet


# ============================================================
# ПЕЧАТЬ НАПРЯМУЮ ЧЕРЕЗ ДРАЙВЕР WINDOWS (без системного окна печати)
# ============================================================
# Настройки печати хранятся в структуре DEVMODE. Мы берём её из драйвера
# (там остаются «Настройки печати» Windows: без полей, режим бумаги и т. д.),
# меняем стандартные поля (бумага, ориентация, носитель, разрешение, цвет,
# ICM) и создаём контекст принтера прямо из программы.

DM_ORIENTATION, DM_PAPERSIZE, DM_COPIES = 0x1, 0x2, 0x100
DM_PAPERLENGTH, DM_PAPERWIDTH = 0x4, 0x8
DM_PRINTQUALITY, DM_COLOR, DM_YRESOLUTION = 0x400, 0x800, 0x2000
DM_FORMNAME, DM_ICMMETHOD, DM_MEDIATYPE = 0x10000, 0x800000, 0x2000000
DM_OUT_BUFFER, DM_PROMPT, DM_IN_BUFFER = 2, 4, 8
DC_PAPERS, DC_PAPERSIZE, DC_ENUMRESOLUTIONS = 2, 3, 13
DC_PAPERNAMES, DC_MEDIATYPENAMES, DC_MEDIATYPES = 16, 34, 35
HORZRES, VERTRES, LOGPIXELSX, LOGPIXELSY = 8, 10, 88, 90
PHYSICALWIDTH, PHYSICALHEIGHT, PHYSICALOFFSETX, PHYSICALOFFSETY = (
    110, 111, 112, 113)


class DEVMODEW(ctypes.Structure):
    """Стандартная часть DEVMODEW (220 байт); размеры полей фиксированы."""
    _fields_ = [
        ("dmDeviceName", ctypes.c_uint16 * 32),
        ("dmSpecVersion", ctypes.c_uint16),
        ("dmDriverVersion", ctypes.c_uint16),
        ("dmSize", ctypes.c_uint16),
        ("dmDriverExtra", ctypes.c_uint16),
        ("dmFields", ctypes.c_uint32),
        ("dmOrientation", ctypes.c_int16),
        ("dmPaperSize", ctypes.c_int16),
        ("dmPaperLength", ctypes.c_int16),
        ("dmPaperWidth", ctypes.c_int16),
        ("dmScale", ctypes.c_int16),
        ("dmCopies", ctypes.c_int16),
        ("dmDefaultSource", ctypes.c_int16),
        ("dmPrintQuality", ctypes.c_int16),
        ("dmColor", ctypes.c_int16),
        ("dmDuplex", ctypes.c_int16),
        ("dmYResolution", ctypes.c_int16),
        ("dmTTOption", ctypes.c_int16),
        ("dmCollate", ctypes.c_int16),
        ("dmFormName", ctypes.c_uint16 * 32),
        ("dmLogPixels", ctypes.c_uint16),
        ("dmBitsPerPel", ctypes.c_uint32),
        ("dmPelsWidth", ctypes.c_uint32),
        ("dmPelsHeight", ctypes.c_uint32),
        ("dmDisplayFlags", ctypes.c_uint32),
        ("dmDisplayFrequency", ctypes.c_uint32),
        ("dmICMMethod", ctypes.c_uint32),
        ("dmICMIntent", ctypes.c_uint32),
        ("dmMediaType", ctypes.c_uint32),
        ("dmDitherType", ctypes.c_uint32),
        ("dmReserved1", ctypes.c_uint32),
        ("dmReserved2", ctypes.c_uint32),
        ("dmPanningWidth", ctypes.c_uint32),
        ("dmPanningHeight", ctypes.c_uint32),
    ]


class DOCINFOW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_int),
                ("lpszDocName", ctypes.c_wchar_p),
                ("lpszOutput", ctypes.c_wchar_p),
                ("lpszDatatype", ctypes.c_wchar_p),
                ("fwType", ctypes.c_uint32)]


_WIN_API = None


def _win_api():
    """Функции winspool и gdi32 (только в Windows)."""
    global _WIN_API
    if _WIN_API is not None:
        return _WIN_API
    if sys.platform != "win32":
        return None
    try:
        import types as _types
        spool = ctypes.WinDLL("winspool.drv", use_last_error=True)
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        vp, wp = ctypes.c_void_p, ctypes.c_wchar_p
        spool.OpenPrinterW.argtypes = [wp, ctypes.POINTER(vp), vp]
        spool.OpenPrinterW.restype = ctypes.c_int
        spool.ClosePrinter.argtypes = [vp]
        spool.ClosePrinter.restype = ctypes.c_int
        spool.DocumentPropertiesW.argtypes = [vp, vp, wp, vp, vp,
                                              ctypes.c_uint32]
        spool.DocumentPropertiesW.restype = ctypes.c_long
        spool.DeviceCapabilitiesW.argtypes = [wp, wp, ctypes.c_uint16, vp, vp]
        spool.DeviceCapabilitiesW.restype = ctypes.c_int
        gdi.CreateDCW.argtypes = [wp, wp, wp, vp]
        gdi.CreateDCW.restype = vp
        gdi.DeleteDC.argtypes = [vp]
        gdi.GetDeviceCaps.argtypes = [vp, ctypes.c_int]
        gdi.GetDeviceCaps.restype = ctypes.c_int
        gdi.StartDocW.argtypes = [vp, vp]
        gdi.StartDocW.restype = ctypes.c_int
        for name in ("StartPage", "EndPage", "EndDoc", "AbortDoc"):
            fn = getattr(gdi, name)
            fn.argtypes = [vp]
            fn.restype = ctypes.c_int
        _WIN_API = _types.SimpleNamespace(
            OpenPrinterW=spool.OpenPrinterW, ClosePrinter=spool.ClosePrinter,
            DocumentPropertiesW=spool.DocumentPropertiesW,
            DeviceCapabilitiesW=spool.DeviceCapabilitiesW,
            CreateDCW=gdi.CreateDCW, DeleteDC=gdi.DeleteDC,
            GetDeviceCaps=gdi.GetDeviceCaps, StartDocW=gdi.StartDocW,
            StartPage=gdi.StartPage, EndPage=gdi.EndPage, EndDoc=gdi.EndDoc,
            AbortDoc=gdi.AbortDoc)
    except Exception:
        logger.exception("Не удалось подключить функции печати Windows")
        return None
    return _WIN_API


def native_print_available():
    return _win_api() is not None


def _wstr(array):
    return bytes(array).decode("utf-16-le", "ignore").split("\x00")[0]


def _set_wstr(array, text):
    data = text.encode("utf-16-le")[:62].ljust(64, b"\x00")
    ctypes.memmove(array, data, 64)


def draw_dib(hdc, image, rect):
    """Рисует PIL-картинку в контекст принтера (Pillow, Windows)."""
    from PIL import ImageWin
    ImageWin.Dib(image.convert("RGB")).draw(hdc, rect)


class NativePrinter:
    """Принтер Windows: возможности драйвера, DEVMODE и печать из программы."""

    def __init__(self, name):
        self.name = name
        self.api = _win_api()
        self.handle = None

    def open(self):
        handle = ctypes.c_void_p()
        if not self.api.OpenPrinterW(self.name, ctypes.byref(handle), None):
            raise OSError(f"Не удалось открыть принтер «{self.name}»")
        self.handle = handle

    def close(self):
        if self.handle is not None:
            self.api.ClosePrinter(self.handle)
            self.handle = None

    def _caps_count(self, code):
        return int(self.api.DeviceCapabilitiesW(self.name, None, code,
                                                None, None))

    def capabilities(self):
        """Бумага (форма, размер), носители и разрешения из драйвера."""
        api, caps = self.api, {"papers": [], "media": [], "resolutions": []}
        n = self._caps_count(DC_PAPERNAMES)
        if n > 0:
            names = ctypes.create_string_buffer(n * 128)
            api.DeviceCapabilitiesW(self.name, None, DC_PAPERNAMES, names,
                                    None)
            ids = (ctypes.c_uint16 * n)()
            api.DeviceCapabilitiesW(self.name, None, DC_PAPERS, ids, None)
            sizes = (ctypes.c_int32 * (2 * n))()
            api.DeviceCapabilitiesW(self.name, None, DC_PAPERSIZE, sizes,
                                    None)
            raw = names.raw
            for i in range(n):
                name = raw[i * 128:(i + 1) * 128].decode(
                    "utf-16-le", "ignore").split("\x00")[0]
                w, h = sizes[2 * i] / 10.0, sizes[2 * i + 1] / 10.0
                if w > 0 and h > 0:
                    caps["papers"].append({"id": int(ids[i]), "name": name,
                                           "w": min(w, h), "h": max(w, h)})
        n = self._caps_count(DC_MEDIATYPENAMES)
        if n > 0:
            names = ctypes.create_string_buffer(n * 128)
            api.DeviceCapabilitiesW(self.name, None, DC_MEDIATYPENAMES,
                                    names, None)
            ids = (ctypes.c_uint32 * n)()
            api.DeviceCapabilitiesW(self.name, None, DC_MEDIATYPES, ids,
                                    None)
            raw = names.raw
            for i in range(n):
                name = raw[i * 128:(i + 1) * 128].decode(
                    "utf-16-le", "ignore").split("\x00")[0]
                caps["media"].append({"id": int(ids[i]), "name": name})
        n = self._caps_count(DC_ENUMRESOLUTIONS)
        if n > 0:
            res = (ctypes.c_int32 * (2 * n))()
            api.DeviceCapabilitiesW(self.name, None, DC_ENUMRESOLUTIONS, res,
                                    None)
            caps["resolutions"] = [(int(res[2 * i]), int(res[2 * i + 1]))
                                   for i in range(n)]
        return caps

    def default_devmode(self):
        size = int(self.api.DocumentPropertiesW(
            None, self.handle, self.name, None, None, 0))
        if size <= 0:
            raise OSError("Драйвер не вернул настройки принтера")
        buf = (ctypes.c_char * size)()
        if self.api.DocumentPropertiesW(None, self.handle, self.name, buf,
                                        None, DM_OUT_BUFFER) != 1:
            raise OSError("Не удалось прочитать настройки драйвера")
        return buf.raw

    def make_devmode(self, base, opts):
        """Накладывает наши параметры на настройки драйвера и отдаёт их
        драйверу на проверку (он поправит то, что не поддерживает)."""
        buf = (ctypes.c_char * len(base)).from_buffer_copy(base)
        dm = DEVMODEW.from_buffer(buf)
        paper = opts.get("paper")
        if paper and paper.get("user"):
            dm.dmPaperSize = 256                  # DMPAPER_USER
            dm.dmPaperLength = int(round(paper["h"] * 10))
            dm.dmPaperWidth = int(round(paper["w"] * 10))
            dm.dmFields |= DM_PAPERSIZE | DM_PAPERLENGTH | DM_PAPERWIDTH
            dm.dmFields &= ~DM_FORMNAME
        elif paper:
            dm.dmPaperSize = int(paper["id"])
            dm.dmFields |= DM_PAPERSIZE
            dm.dmFields &= ~(DM_PAPERLENGTH | DM_PAPERWIDTH)
            if len(paper["name"]) <= 31:          # имя формы в DEVMODE ≤ 31
                dm.dmFields |= DM_FORMNAME
                _set_wstr(dm.dmFormName, paper["name"])
            else:
                dm.dmFields &= ~DM_FORMNAME       # решает номер бумаги
        dm.dmOrientation = 2 if opts.get("landscape") else 1
        dm.dmCopies = 1
        dm.dmFields |= DM_ORIENTATION | DM_COPIES
        if opts.get("media") is not None:
            dm.dmMediaType = int(opts["media"])
            dm.dmFields |= DM_MEDIATYPE
        if opts.get("resolution"):
            x, y = opts["resolution"]
            dm.dmPrintQuality = int(x)
            dm.dmYResolution = int(y)
            dm.dmFields |= DM_PRINTQUALITY | DM_YRESOLUTION
        dm.dmColor = 1 if opts.get("gray") else 2
        dm.dmFields |= DM_COLOR
        if opts.get("icm_off"):
            dm.dmICMMethod = 1                    # DMICMMETHOD_NONE
            dm.dmFields |= DM_ICMMETHOD
        out = (ctypes.c_char * len(base))()
        result = self.api.DocumentPropertiesW(
            None, self.handle, self.name, out, buf,
            DM_IN_BUFFER | DM_OUT_BUFFER)
        return out.raw if result == 1 else buf.raw

    def prompt(self, hwnd, devmode):
        """Окно свойств драйвера — по желанию, для скрытых настроек
        (без полей, режим печати). Возвращает новый DEVMODE или None."""
        buf = (ctypes.c_char * len(devmode)).from_buffer_copy(devmode)
        out = (ctypes.c_char * len(devmode))()
        result = self.api.DocumentPropertiesW(
            hwnd, self.handle, self.name, out, buf,
            DM_IN_BUFFER | DM_PROMPT | DM_OUT_BUFFER)
        return out.raw if result == 1 else None

    @staticmethod
    def read_devmode(devmode):
        buf = (ctypes.c_char * len(devmode)).from_buffer_copy(devmode)
        dm = DEVMODEW.from_buffer(buf)
        return {"paper_id": int(dm.dmPaperSize), "form": _wstr(dm.dmFormName),
                "landscape": int(dm.dmOrientation) == 2,
                "media": int(dm.dmMediaType),
                "resolution": (int(dm.dmPrintQuality), int(dm.dmYResolution)),
                "gray": int(dm.dmColor) == 1}

    def _dc(self, devmode):
        buf = (ctypes.c_char * len(devmode)).from_buffer_copy(devmode)
        dc = self.api.CreateDCW("WINSPOOL", self.name, None, buf)
        if not dc:
            raise OSError("Не удалось создать контекст принтера")
        return dc

    def _metrics(self, dc):
        get = self.api.GetDeviceCaps
        return {"dpi_x": get(dc, LOGPIXELSX) or 300,
                "dpi_y": get(dc, LOGPIXELSY) or 300,
                "phys_w": get(dc, PHYSICALWIDTH),
                "phys_h": get(dc, PHYSICALHEIGHT),
                "off_x": get(dc, PHYSICALOFFSETX),
                "off_y": get(dc, PHYSICALOFFSETY),
                "hres": get(dc, HORZRES), "vres": get(dc, VERTRES)}

    def metrics(self, devmode):
        dc = self._dc(devmode)
        try:
            return self._metrics(dc)
        finally:
            self.api.DeleteDC(dc)

    def print_job(self, devmode, doc_name, sheets, overscan_mm=0.0,
                  draw=draw_dib):
        """Печатает листы из итератора sheets (PIL-картинки)."""
        api = self.api
        dc = self._dc(devmode)
        count = 0
        started = False
        try:
            m = self._metrics(dc)
            info = DOCINFOW()
            info.cbSize = ctypes.sizeof(DOCINFOW)
            info.lpszDocName = doc_name
            if api.StartDocW(dc, ctypes.byref(info)) <= 0:
                raise OSError("Принтер не принял задание на печать")
            started = True
            over_x = overscan_mm / 25.4 * m["dpi_x"]
            over_y = overscan_mm / 25.4 * m["dpi_y"]
            for sheet in sheets:
                if (m["phys_w"] > m["phys_h"]) != (sheet.width > sheet.height):
                    sheet = sheet.rotate(90, expand=True)
                if api.StartPage(dc) <= 0:
                    raise OSError("Не удалось начать страницу")
                rect = (round(-m["off_x"] - over_x),
                        round(-m["off_y"] - over_y),
                        round(m["phys_w"] - m["off_x"] + over_x),
                        round(m["phys_h"] - m["off_y"] + over_y))
                draw(dc, sheet, rect)
                api.EndPage(dc)
                count += 1
            api.EndDoc(dc)
        except Exception:
            if started:
                api.AbortDoc(dc)
            raise
        finally:
            api.DeleteDC(dc)
        return count


def rotate_qimage(image, turns=1):
    transform = QTransform()
    transform.rotate(90 * turns)
    return image.transformed(transform,
                             Qt.TransformationMode.SmoothTransformation)


def center_square(image):
    side = min(image.width(), image.height())
    return image.copy((image.width() - side) // 2,
                      (image.height() - side) // 2, side, side)


def rounded_pixmap(image, size_px, radius_px, dpr=2.0):
    pixmap = QPixmap(size_px, size_px)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size_px, size_px), radius_px, radius_px)
    painter.setClipPath(path)
    painter.drawImage(0, 0, image.scaled(
        size_px, size_px, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation))
    painter.end()
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


# ============================================================
# ПАЛИТРА И ОБЩИЕ ФУНКЦИИ РИСОВАНИЯ
# ============================================================

class Theme:
    """Текущие цвета интерфейса. Заполняется функцией apply_theme_tokens."""
    dark = False


T = Theme()
TEXT = QColor(28, 28, 30)
SECONDARY = QColor(60, 60, 67, 153)
ACCENT = QColor(28, 28, 30)
SHADOW = 8          # запас под тень вокруг панелей
PAD = 16            # внутренний отступ панелей
GAP = 16            # расстояние между панелями (SHADOW * 2)
CAPTION_REF_K = 6.0  # px/мм для кэша картинки подписи

# Светлая тема: матовое белое стекло на сером фоне.
# Тёмная тема: мягкий угольный фон и полупрозрачные светлые панели,
# как в тёмной теме Perplexity. Цвета строго монохромные.
THEME_LIGHT = dict(
    text=(28, 28, 30), secondary=(60, 60, 67, 153), accent=(28, 28, 30),
    bg1=(240, 240, 242), bg2=(218, 218, 223),
    blobs=[(255, 255, 255, 190), (120, 120, 128, 90), (255, 255, 255, 120)],
    overlay=(255, 255, 255, 55), photo_opacity=0.9,
    panel_shadow=11,
    panel_fill=[(255, 255, 255, 196), (255, 255, 255, 150),
                (255, 255, 255, 176)],
    panel_edge=[(255, 255, 255, 255), (255, 255, 255, 50),
                (255, 255, 255, 50), (255, 255, 255, 225)],
    btn_shadow=8, btn_shadow_strong=12,
    btn_primary=(28, 28, 30, 238), btn_primary_text=(255, 255, 255),
    btn_primary_hover=(255, 255, 255), btn_primary_hover_a=26,
    btn_pill=(255, 255, 255, 238),
    btn_fill=(255, 255, 255), btn_fill_a=92, btn_fill_g=40,
    btn_press=(118, 118, 128), btn_press_a=26, btn_press_g=12,
    rim_primary=[(255, 255, 255, 120), (255, 255, 255, 12),
                 (255, 255, 255, 12), (255, 255, 255, 80)],
    rim_normal=[(255, 255, 255, 255), (255, 255, 255, 40),
                (255, 255, 255, 40), (255, 255, 255, 235)],
    btn_outline=(0, 0, 0, 16),
    track_fill=(118, 118, 128, 40), track_outline=(255, 255, 255, 150),
    text_disabled=(60, 60, 67, 110),
    slider_track=(118, 118, 128, 60), thumb_fill=(255, 255, 255, 250),
    thumb_shadow=22, thumb_outline=(0, 0, 0, 22),
    combo_arrow=(60, 60, 67, 150), sep=(60, 60, 67, 36),
    card_shadow=16, hint_bg=(28, 28, 30, 190), hint_fg=(255, 255, 255),
    examples_bg=(237, 237, 239), examples_text=(28, 28, 30),
    examples_text2=(90, 90, 96), examples_hint=(107, 107, 112),
    window=(242, 242, 244), base=(255, 255, 255), button=(238, 238, 240),
    css=dict(
        text="#1C1C1E", muted="rgba(60,60,67,0.62)",
        text_disabled="rgba(60,60,67,0.42)",
        field_bg="rgba(255,255,255,0.62)", field_border="rgba(255,255,255,0.9)",
        field_focus_bg="rgba(255,255,255,0.85)",
        field_focus_border="rgba(28,28,30,0.75)",
        selection="rgba(28,28,30,0.25)", combo_hover="rgba(255,255,255,0.8)",
        list_hover="rgba(255,255,255,0.45)", list_sel="rgba(255,255,255,0.85)",
        dialog_bg="#F6F6F8", dlg_btn="#EEEEF0", dlg_btn_hover="#E4E4E7",
        dlg_btn_border="rgba(0,0,0,0.10)", default_bg="#1C1C1E",
        default_fg="#FFFFFF", tip_bg="#1C1C1E", tip_fg="#FFFFFF",
        scroll="rgba(60,60,67,0.28)", scroll_hover="rgba(60,60,67,0.45)",
        popup_bg="rgba(250,250,252,0.97)", popup_border="rgba(0,0,0,0.10)",
        popup_hover="rgba(28,28,30,0.07)", popup_sel="rgba(28,28,30,0.12)",
        menu_bg="#FAFAFC", menu_border="rgba(0,0,0,0.12)",
        menu_sel="rgba(28,28,30,0.09)", menu_disabled="rgba(60,60,67,0.40)",
        error="#B3261E"),
)

THEME_DARK = dict(
    text=(232, 232, 228), secondary=(232, 232, 228, 140),
    accent=(232, 232, 228),
    bg1=(31, 32, 32), bg2=(22, 23, 23),
    blobs=[(70, 72, 72, 90), (0, 0, 0, 120), (90, 92, 92, 55)],
    overlay=(20, 21, 21, 175), photo_opacity=0.8,
    panel_shadow=46,
    panel_fill=[(255, 255, 255, 22), (255, 255, 255, 13),
                (255, 255, 255, 18)],
    panel_edge=[(255, 255, 255, 52), (255, 255, 255, 14),
                (255, 255, 255, 14), (255, 255, 255, 40)],
    btn_shadow=30, btn_shadow_strong=44,
    btn_primary=(232, 232, 228, 244), btn_primary_text=(25, 26, 26),
    btn_primary_hover=(0, 0, 0), btn_primary_hover_a=24,
    btn_pill=(66, 68, 68, 245),
    btn_fill=(255, 255, 255), btn_fill_a=24, btn_fill_g=16,
    btn_press=(0, 0, 0), btn_press_a=36, btn_press_g=22,
    rim_primary=[(255, 255, 255, 110), (255, 255, 255, 8),
                 (255, 255, 255, 8), (255, 255, 255, 70)],
    rim_normal=[(255, 255, 255, 80), (255, 255, 255, 14),
                (255, 255, 255, 14), (255, 255, 255, 64)],
    btn_outline=(0, 0, 0, 70),
    track_fill=(255, 255, 255, 24), track_outline=(255, 255, 255, 26),
    text_disabled=(232, 232, 228, 115),
    slider_track=(255, 255, 255, 36), thumb_fill=(236, 236, 232, 250),
    thumb_shadow=70, thumb_outline=(0, 0, 0, 50),
    combo_arrow=(232, 232, 228, 160), sep=(255, 255, 255, 28),
    card_shadow=70, hint_bg=(232, 232, 228, 225), hint_fg=(25, 26, 26),
    examples_bg=(25, 26, 26), examples_text=(232, 232, 228),
    examples_text2=(154, 156, 154), examples_hint=(142, 144, 142),
    window=(25, 26, 26), base=(32, 34, 34), button=(43, 45, 45),
    css=dict(
        text="#E8E8E4", muted="rgba(232,232,228,0.55)",
        text_disabled="rgba(232,232,228,0.34)",
        field_bg="rgba(255,255,255,0.07)", field_border="rgba(255,255,255,0.10)",
        field_focus_bg="rgba(255,255,255,0.10)",
        field_focus_border="rgba(232,232,228,0.60)",
        selection="rgba(232,232,228,0.30)", combo_hover="rgba(255,255,255,0.11)",
        list_hover="rgba(255,255,255,0.07)", list_sel="rgba(255,255,255,0.13)",
        dialog_bg="#202222", dlg_btn="#2B2D2D", dlg_btn_hover="#353737",
        dlg_btn_border="rgba(255,255,255,0.10)", default_bg="#E8E8E4",
        default_fg="#191A1A", tip_bg="#E8E8E4", tip_fg="#191A1A",
        scroll="rgba(232,232,228,0.25)", scroll_hover="rgba(232,232,228,0.40)",
        popup_bg="rgba(34,36,36,0.98)", popup_border="rgba(255,255,255,0.10)",
        popup_hover="rgba(255,255,255,0.08)", popup_sel="rgba(255,255,255,0.14)",
        menu_bg="#232525", menu_border="rgba(255,255,255,0.12)",
        menu_sel="rgba(255,255,255,0.10)", menu_disabled="rgba(232,232,228,0.35)",
        error="#F2B8B5"),
)


def _to_color(value):
    if isinstance(value, tuple):
        return QColor(*value)
    if isinstance(value, list):
        return [_to_color(v) for v in value]
    return value


def apply_theme_tokens(dark):
    """Заполняет T и глобальные TEXT / SECONDARY / ACCENT цветами темы."""
    global TEXT, SECONDARY, ACCENT
    data = THEME_DARK if dark else THEME_LIGHT
    T.dark = dark
    for key, value in data.items():
        setattr(T, key, value if key == "css" else _to_color(value))
    TEXT, SECONDARY, ACCENT = T.text, T.secondary, T.accent


def system_is_dark():
    """Тёмная ли тема в системе (Windows: реестр, иначе Qt)."""
    if sys.platform.startswith("win"):
        try:
            import winreg
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion"
                    r"\Themes\Personalize") as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        except Exception:
            pass
    try:
        return (QApplication.styleHints().colorScheme()
                == Qt.ColorScheme.Dark)
    except Exception:
        return False


def resolve_dark(mode):
    if mode == "dark":
        return True
    if mode == "light":
        return False
    return system_is_dark()


def make_palette():
    palette = QPalette()
    css = T.css
    for role, color in (
            (QPalette.ColorRole.Window, T.window),
            (QPalette.ColorRole.WindowText, T.text),
            (QPalette.ColorRole.Base, T.base),
            (QPalette.ColorRole.AlternateBase, T.window),
            (QPalette.ColorRole.Text, T.text),
            (QPalette.ColorRole.Button, T.button),
            (QPalette.ColorRole.ButtonText, T.text),
            (QPalette.ColorRole.ToolTipBase, QColor(css["tip_bg"])),
            (QPalette.ColorRole.ToolTipText, QColor(css["tip_fg"])),
            (QPalette.ColorRole.Highlight, T.accent),
            (QPalette.ColorRole.HighlightedText, QColor(css["default_fg"])),
            (QPalette.ColorRole.PlaceholderText, T.secondary)):
        palette.setColor(role, color)
    return palette


QSS_TEMPLATE = """
QLabel { color: @text@; background: transparent; }
QLabel#title { font-size: 20px; font-weight: 700; }
QLabel#section { font-size: 15px; font-weight: 600; }
QLabel#muted { color: @muted@; font-size: 12px; }
QLabel#value { color: @muted@; }
QLabel:disabled { color: @text_disabled@; }
QLabel#section:disabled { color: @text_disabled@; }
QLabel#muted:disabled { color: @text_disabled@; }
QLabel#value:disabled { color: @text_disabled@; }

QLineEdit {
    background: @field_bg@;
    border: 1px solid @field_border@;
    border-radius: 14px; padding: 8px 14px; color: @text@;
    selection-background-color: @selection@;
}
QLineEdit:focus { border: 1px solid @field_focus_border@;
                  background: @field_focus_bg@; }
QLineEdit:disabled { color: @text_disabled@; background: @field_bg@;
                     border: 1px solid @field_border@; }

QComboBox {
    background: @field_bg@;
    border: 1px solid @field_border@;
    border-radius: 14px; padding: 0px 40px 0px 14px; color: @text@;
}
QComboBox:hover { background: @combo_hover@; }
QComboBox:disabled { color: @text_disabled@; background: @field_bg@; }
QComboBox::drop-down { border: none; width: 0px; }
QComboBox::down-arrow { image: none; }

QListWidget { background: transparent; border: none; outline: 0; }
QListWidget::item { border-radius: 14px; padding: 6px; color: @text@; }
QListWidget::item:hover { background: @list_hover@; }
QListWidget::item:selected, QListWidget::item:selected:!active {
    background: @list_sel@; color: @text@; }

QMessageBox, QDialog { background: @dialog_bg@; }
QMessageBox QLabel, QDialog QLabel { color: @text@; background: transparent; }
QMessageBox QPushButton, QInputDialog QPushButton {
    background: @dlg_btn@; color: @text@;
    border: 1px solid @dlg_btn_border@; border-radius: 12px;
    padding: 8px 24px; min-width: 80px;
}
QMessageBox QPushButton:hover, QInputDialog QPushButton:hover {
    background: @dlg_btn_hover@; }
QMessageBox QPushButton:default, QInputDialog QPushButton:default {
    background: @default_bg@; color: @default_fg@;
    border: 1px solid @default_bg@; }
QToolTip { background: @tip_bg@; color: @tip_fg@; border: none;
           padding: 6px 10px; }

QMenuBar { background: transparent; color: @text@; padding: 2px 6px; }
QMenuBar::item { background: transparent; padding: 5px 12px;
                 border-radius: 8px; }
QMenuBar::item:selected { background: @menu_sel@; }
QMenu { background: @menu_bg@; color: @text@;
        border: 1px solid @menu_border@; padding: 6px; }
QMenu::item { padding: 7px 30px 7px 28px; border-radius: 7px; }
QMenu::item:selected { background: @menu_sel@; }
QMenu::item:disabled { color: @menu_disabled@; }
QMenu::separator { height: 1px; background: @menu_border@;
                   margin: 5px 8px; }
QMenu::indicator { width: 14px; height: 14px; left: 8px; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 4px; }
QScrollBar::handle:vertical { background: @scroll@;
                              border-radius: 3px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: @scroll_hover@; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical
    { background: transparent; }
"""


def build_qss():
    text = QSS_TEMPLATE
    for key, value in T.css.items():
        text = text.replace(f"@{key}@", value)
    return text


def apply_app_theme(mode):
    """Применяет тему ко всему приложению. Возвращает True для тёмной."""
    app = QApplication.instance()
    try:
        if mode == "system":
            app.styleHints().unsetColorScheme()
        else:
            app.styleHints().setColorScheme(
                Qt.ColorScheme.Dark if mode == "dark" else Qt.ColorScheme.Light)
    except Exception:
        pass
    dark = resolve_dark(mode)
    apply_theme_tokens(dark)
    app.setPalette(make_palette())
    app.setStyleSheet(build_qss())
    return dark


apply_theme_tokens(False)


def paint_glass(p, r, radius, shadow=True):
    """Матовое стекло: тень, градиентная заливка, световая кромка."""
    p.setPen(Qt.PenStyle.NoPen)

    if shadow:
        for i in range(6):
            alpha = int(T.panel_shadow * (1 - i / 6))
            p.setBrush(QColor(0, 0, 0, alpha))
            p.drawRoundedRect(r.adjusted(-i, -i + 2, i, i + 2),
                              radius + i, radius + i)

    fill = QLinearGradient(r.topLeft(), r.bottomRight())
    for pos, color in zip((0.0, 0.55, 1.0), T.panel_fill):
        fill.setColorAt(pos, color)
    p.setBrush(QBrush(fill))
    p.drawRoundedRect(r, radius, radius)

    edge = QLinearGradient(r.topLeft(), r.bottomRight())
    for pos, color in zip((0.0, 0.3, 0.7, 1.0), T.panel_edge):
        edge.setColorAt(pos, color)
    p.setPen(QPen(QBrush(edge), 1.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r.adjusted(0.6, 0.6, -0.6, -0.6), radius, radius)



class FrameClock(QObject):
    """Один клок кадров на приложение, синхронизированный с монитором.

    На Windows частоту и фазу задаёт DwmFlush: он возвращает управление на
    каждом вертикальном синхроимпульсе текущего дисплея (30/60/100/144 Гц —
    столько, сколько реально настроено). На остальных платформах или при
    ошибке DWM используется точный QTimer с частотой QScreen.refreshRate().
    """

    _instance = None
    _vsync = Signal()
    _fallback_requested = Signal()
    frame = Signal(float)       # dt в секундах, для внешних наблюдателей

    @classmethod
    def instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, parent=None):
        super().__init__(parent)
        self._subscribers = set()
        self._wanted = threading.Event()
        self._stop = threading.Event()
        self._pending = threading.Event()
        self._last_time = None
        self._thread = None
        self._timer = None
        self._dwmapi = None
        self._dwm = None
        self._dwm_checked = False
        self._source = "idle"
        self._native_error = ""
        self._vsync.connect(self._on_vsync,
                            Qt.ConnectionType.QueuedConnection)
        self._fallback_requested.connect(
            self._activate_timer, Qt.ConnectionType.QueuedConnection)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    def screen_rate(self):
        app = QApplication.instance()
        if app is not None:
            screen = app.primaryScreen()
            if screen is not None:
                try:
                    rate = float(screen.refreshRate())
                    if rate > 0:
                        return rate
                except Exception:
                    pass
        return 60.0

    def source_label(self):
        if self._source == "timer":
            return f"QTimer · {self.screen_rate():.0f} Гц"
        if self._source == "dwm":
            return f"DWM/vsync · экран {self.screen_rate():.0f} Гц"
        if sys.platform == "win32":
            return f"DWM/vsync · экран {self.screen_rate():.0f} Гц"
        return f"QTimer · {self.screen_rate():.0f} Гц"

    def register(self, subscriber):
        self._subscribers.add(subscriber)
        if not self._wanted.is_set():
            self._last_time = time.perf_counter()
            self._wanted.set()
            self._ensure_source()

    def unregister(self, subscriber):
        self._subscribers.discard(subscriber)
        if not self._subscribers:
            self._wanted.clear()
            if self._timer is not None:
                self._timer.stop()

    def _load_dwm(self):
        if self._dwm_checked:
            return
        self._dwm_checked = True
        if sys.platform != "win32":
            return
        try:
            self._dwmapi = ctypes.WinDLL("dwmapi")
            self._dwm = self._dwmapi.DwmFlush
            self._dwm.argtypes = []
            self._dwm.restype = ctypes.c_long
        except Exception as error:
            self._native_error = repr(error)
            self._dwm = None

    def _ensure_source(self):
        if self._source == "timer":
            if self._timer is not None and self._wanted.is_set():
                self._timer.start()
            return
        if (self._source == "dwm" and self._thread is not None
                and self._thread.is_alive()):
            return
        if os.environ.get("POLAROID_FRAME_TIMER") == "1":
            self._activate_timer()
            return
        self._load_dwm()
        if self._dwm is None:
            self._activate_timer()
            return
        self._source = "dwm"
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._dwm_loop, name="polaroid-vsync", daemon=True)
        self._thread.start()

    def _dwm_loop(self):
        try:
            logger.info("FrameClock: DWM-поток запущен")
            while not self._stop.is_set():
                if not self._wanted.wait(0.1):
                    continue
                if self._stop.is_set():
                    break
                result = self._dwm()
                if result != 0:
                    self._native_error = f"DwmFlush HRESULT {result}"
                    logger.error("FrameClock: %s", self._native_error)
                    self._fallback_requested.emit()
                    break
                if not self._wanted.is_set():
                    continue
                # Если GUI не успел обработать предыдущий кадр, не копим очередь.
                if not self._pending.is_set():
                    self._pending.set()
                    self._vsync.emit()
        except Exception as error:
            self._native_error = repr(error)
            try:
                self._fallback_requested.emit()
            except Exception:
                pass

    def _activate_timer(self, *_):
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.timeout.connect(self._on_timer)
        rate = max(1.0, self.screen_rate())
        self._timer.setInterval(max(1, int(round(1000.0 / rate))))
        self._source = "timer"
        if self._wanted.is_set():
            self._timer.start()

    def _on_timer(self):
        if self._wanted.is_set():
            self._frame()

    def _on_vsync(self):
        self._pending.clear()
        if self._wanted.is_set():
            self._frame()

    def _frame(self):
        now = time.perf_counter()
        last = self._last_time if self._last_time is not None else now
        dt = max(0.0, min(0.1, now - last))
        self._last_time = now
        for subscriber in list(self._subscribers):
            try:
                subscriber._advance(dt)
            except Exception:
                logger.exception("Ошибка кадровой анимации; отключаю %r",
                                 subscriber)
                self._subscribers.discard(subscriber)
        if not self._subscribers:
            self._wanted.clear()
            if self._timer is not None:
                self._timer.stop()
        self.frame.emit(dt)

    def shutdown(self):
        self._stop.set()
        self._wanted.set()
        if self._timer is not None:
            self._timer.stop()
        thread = self._thread
        if (thread is not None and thread.is_alive()
                and thread is not threading.current_thread()):
            thread.join(timeout=0.5)
        self._subscribers.clear()


class FrameTween(QObject):
    """Замена QVariantAnimation, которую двигает FrameClock (а не 60-Гц таймер)."""

    valueChanged = Signal(float)
    finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._duration = 300
        self._start_value = 0.0
        self._end_value = 1.0
        self._easing = QEasingCurve(QEasingCurve.Type.Linear)
        self._elapsed = 0.0
        self._running = False

    def setDuration(self, duration):
        self._duration = max(1, int(duration))

    def setStartValue(self, value):
        self._start_value = float(value)

    def setEndValue(self, value):
        self._end_value = float(value)

    def setEasingCurve(self, curve):
        self._easing = QEasingCurve(curve)

    def start(self):
        self._elapsed = 0.0
        if not self._running:
            self._running = True
            FrameClock.instance().register(self)
        self.valueChanged.emit(self._value_at(0.0))

    def stop(self):
        if self._running:
            self._running = False
            FrameClock.instance().unregister(self)

    def _value_at(self, progress):
        eased = self._easing.valueForProgress(progress)
        return self._start_value + (self._end_value - self._start_value) * eased

    def _advance(self, dt):
        if not self._running:
            return
        # dt приходит в секундах, а duration задаётся в миллисекундах.
        self._elapsed += dt * 1000.0
        progress = min(1.0, self._elapsed / self._duration)
        self.valueChanged.emit(self._value_at(progress))
        if progress >= 1.0:
            self._running = False
            FrameClock.instance().unregister(self)
            self.finished.emit()


class Springs(QObject):
    """Пружинная физика, которую двигает общий FrameClock.

    Шаг интегрирования зависит от реального dt между кадрами, поэтому при
    30, 60 и 100 Гц анимация проходит за одинаковое время и остаётся плавной.
    """

    changed = Signal()

    def __init__(self, stiffness=420.0, damping=32.0, parent=None):
        super().__init__(parent)
        self.k = stiffness
        self.c = damping
        self.value = {}
        self.vel = {}
        self.target = {}
        self._active = False

    def add(self, name, value=0.0):
        self.value[name] = float(value)
        self.vel[name] = 0.0
        self.target[name] = float(value)

    def get(self, name):
        return self.value[name]

    def go(self, name, target, jump=False):
        target = float(target)
        self.target[name] = target
        if jump:
            self.value[name] = target
            self.vel[name] = 0.0
            self.changed.emit()
            return
        if not self._active:
            self._active = True
            FrameClock.instance().register(self)

    def _advance(self, dt):
        if dt <= 0.0:
            return
        steps = max(1, int(math.ceil(dt / 0.004)))
        h = dt / steps
        moving = False

        for name in self.value:
            x, v, t = self.value[name], self.vel[name], self.target[name]
            if x == t and v == 0.0:
                continue
            for _ in range(steps):
                v += (-self.k * (x - t) - self.c * v) * h
                x += v * h
            if abs(x - t) < 0.002 and abs(v) < 0.02:
                x, v = t, 0.0
            else:
                moving = True
            self.value[name], self.vel[name] = x, v

        self.changed.emit()
        if not moving:
            self._active = False
            FrameClock.instance().unregister(self)


class Bus(QObject):
    loaded = Signal(object, object, int, int)
    load_done = Signal(int)
    fonts = Signal(object)
    export_progress = Signal(int, int)
    export_done = Signal(str, int, float, object)
    export_error = Signal(str)
    export_cancelled = Signal()
    batch_progress = Signal(int, int)
    batch_done = Signal(str, int, object)
    batch_error = Signal(str)


# ============================================================
# ВИДЖЕТЫ
# ============================================================

class Backdrop(QWidget):
    """Фон окна: размытая фотография + мягкие цветные пятна."""

    def __init__(self):
        super().__init__()
        self.cur = None
        self.prev = None
        self.t = 1.0
        self._cache = {}
        self._anim = FrameTween(self)
        self._anim.setDuration(650)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def _on_anim(self, value):
        self.t = float(value)
        self.update()

    def set_image(self, image):
        if image is self.cur:
            return
        self.prev = self.cur
        self.cur = image
        self.t = 0.0
        self._anim.stop()
        self._anim.start()

    def _pixmap(self, image):
        if image is None:
            return None
        key = (image.cacheKey(), self.width(), self.height())
        if key not in self._cache:
            if len(self._cache) > 6:
                self._cache.clear()
            scaled = image.scaled(
                self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation)
            x = (scaled.width() - self.width()) // 2
            y = (scaled.height() - self.height()) // 2
            self._cache[key] = QPixmap.fromImage(
                scaled.copy(x, y, self.width(), self.height()))
        return self._cache[key]

    def paintEvent(self, event):
        p = QPainter(self)
        w, h = self.width(), self.height()

        base = QLinearGradient(0, 0, w, h)
        base.setColorAt(0, T.bg1)
        base.setColorAt(1, T.bg2)
        p.fillRect(self.rect(), QBrush(base))

        for (fx, fy), color in zip(((0.10, 0.12), (0.92, 0.88), (0.78, 0.18)),
                                   T.blobs):
            radius = max(w, h) * 0.5
            blob = QRadialGradient(QPointF(w * fx, h * fy), radius)
            blob.setColorAt(0, color)
            blob.setColorAt(1, QColor(color.red(), color.green(),
                                      color.blue(), 0))
            p.fillRect(self.rect(), QBrush(blob))

        prev = self._pixmap(self.prev)
        if prev is not None and self.t < 1.0:
            p.setOpacity(T.photo_opacity * (1 - self.t))
            p.drawPixmap(0, 0, prev)

        cur = self._pixmap(self.cur)
        if cur is not None:
            p.setOpacity(T.photo_opacity * self.t)
            p.drawPixmap(0, 0, cur)

        p.setOpacity(1.0)
        p.fillRect(self.rect(), T.overlay)


class GlassPanel(QWidget):
    def __init__(self, radius=28):
        super().__init__()
        self.radius = radius

    def content_margins(self):
        m = SHADOW + PAD
        return m, m, m, m

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
        paint_glass(p, rect, self.radius)


def make_panel(layout_cls=QVBoxLayout):
    panel = GlassPanel()
    layout = layout_cls(panel)
    layout.setContentsMargins(*panel.content_margins())
    layout.setSpacing(8)
    return panel, layout


def paint_glass_button(p, r, hover=0.0, primary=False, pressed=0.0,
                       pill=False):
    """Плоское стекло как в iOS 26: без глянца, только материал,
    тонкая световая кромка по диагонали и очень мягкая тень."""
    radius = r.height() / 2
    p.setPen(Qt.PenStyle.NoPen)

    for i in range(7):
        base = T.btn_shadow_strong if (primary or pill) else T.btn_shadow
        p.setBrush(QColor(0, 0, 0, int(base * (1 - i / 7))))
        p.drawRoundedRect(r.adjusted(-i, -i + 3, i, i + 3),
                          radius + i, radius + i)

    path = QPainterPath()
    path.addRoundedRect(r, radius, radius)

    if primary:
        p.setBrush(T.btn_primary)
    elif pill:
        p.setBrush(T.btn_pill)
    else:
        fill = QColor(T.btn_fill)
        fill.setAlpha(int(T.btn_fill_a + T.btn_fill_g * hover))
        p.setBrush(fill)
    p.drawPath(path)

    if not primary and not pill:
        press = QColor(T.btn_press)
        press.setAlpha(int(T.btn_press_a + T.btn_press_g * pressed))
        p.setBrush(press)
        p.drawPath(path)

    if primary and hover > 0.01:
        glow = QColor(T.btn_primary_hover)
        glow.setAlpha(int(T.btn_primary_hover_a * hover))
        p.setBrush(glow)
        p.drawPath(path)

    rim = QLinearGradient(r.topLeft(), r.bottomRight())
    colors = T.rim_primary if primary else T.rim_normal
    for pos, color in zip((0.0, 0.28, 0.72, 1.0), colors):
        rim.setColorAt(pos, color)
    p.setPen(QPen(QBrush(rim), 1.3))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r.adjusted(0.65, 0.65, -0.65, -0.65), radius, radius)

    if not primary:
        p.setPen(QPen(T.btn_outline, 1))
        p.drawRoundedRect(r.adjusted(-0.5, -0.5, 0.5, 0.5),
                          radius + 0.5, radius + 0.5)


class GlassButton(QAbstractButton):
    def __init__(self, text, primary=False):
        super().__init__()
        self.setText(tr(text))
        bind_i18n(self, text)
        self.primary = primary
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(46)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.sp = Springs(520, 22, self)
        self.sp.add("scale", 1.0)
        self.sp.add("hover", 0.0)
        self.sp.changed.connect(self.update)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 40,
                     46)

    def enterEvent(self, event):
        self.sp.go("hover", 1.0)

    def leaveEvent(self, event):
        self.sp.go("hover", 0.0)
        self.sp.go("scale", 1.0)

    def mousePressEvent(self, event):
        self.sp.go("scale", 0.94)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self.sp.go("scale", 1.0)
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        scale = self.sp.get("scale")
        hover = self.sp.get("hover")
        center = QPointF(self.rect().center()) + QPointF(0.5, 0.5)
        p.translate(center)
        p.scale(scale, scale)
        p.translate(-center)

        rect = QRectF(self.rect()).adjusted(4, 3, -4, -5)

        if not self.isEnabled():
            p.setOpacity(0.4)

        paint_glass_button(p, rect, hover, self.primary,
                           1.0 - min(1.0, (scale - 0.94) / 0.06))

        p.setPen(T.btn_primary_text if self.primary else TEXT)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())


class Segmented(QWidget):
    changed = Signal(int)

    def __init__(self, items):
        super().__init__()
        self.items = items
        self.index = 0
        self.setFixedHeight(40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sp = Springs(360, 24, self)
        self.sp.add("x", 0.0)
        self.sp.add("press", 0.0)
        self.sp.changed.connect(self.update)

    def sizeHint(self):
        width = sum(self.fontMetrics().horizontalAdvance(t) + 40
                    for t in self.items)
        return QSize(width + 8, 40)

    def minimumSizeHint(self):
        # Без этого QHBoxLayout сжимал переключатель, и подписи «Вертикально»
        # и «Горизонтально» налезали друг на друга.
        return self.sizeHint()

    def _cell(self):
        return (self.width() - 8) / len(self.items)

    def set_index(self, index, animate=True):
        self.index = index
        self.sp.go("x", index, jump=not animate)

    def mousePressEvent(self, event):
        if not self.isEnabled():
            return
        index = int((event.position().x() - 4) // self._cell())
        index = max(0, min(len(self.items) - 1, index))
        self.sp.go("press", 1.0)
        if index != self.index:
            self.set_index(index)
            self.changed.emit(index)

    def mouseReleaseEvent(self, event):
        self.sp.go("press", 0.0)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        track = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.track_fill)
        p.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        p.setPen(QPen(T.track_outline, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5),
                          track.height() / 2, track.height() / 2)

        cell = self._cell()
        enabled = self.isEnabled()

        if enabled:
            squeeze = 1 + 0.06 * self.sp.get("press")
            pill_w = cell * squeeze
            x = 4 + self.sp.get("x") * cell - (pill_w - cell) / 2
            pill = QRectF(x, 4, pill_w, self.height() - 9)
            paint_glass_button(p, pill, 0.0, False,
                               self.sp.get("press"), pill=True)

        for i, label in enumerate(self.items):
            cell_rect = QRectF(4 + i * cell, 4, cell, self.height() - 8)
            if not enabled:
                color = T.text_disabled
            elif i == self.index:
                color = TEXT
            else:
                color = SECONDARY
            p.setPen(color)
            text = p.fontMetrics().elidedText(
                label, Qt.TextElideMode.ElideRight,
                max(0, int(cell_rect.width()) - 12))
            p.drawText(cell_rect, Qt.AlignmentFlag.AlignCenter, text)


class ChevronButton(QAbstractButton):
    """Круглая кнопка со стрелкой: вниз — панель свёрнута, вверх — открыта."""

    def __init__(self):
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(46, 46)
        self.sp = Springs(520, 22, self)
        self.sp.add("scale", 1.0)
        self.sp.add("hover", 0.0)
        self.sp.add("flip", 0.0)
        self.sp.changed.connect(self.update)

    def set_expanded(self, expanded, animate=True):
        self.sp.go("flip", 1.0 if expanded else 0.0, jump=not animate)

    def enterEvent(self, event):
        self.sp.go("hover", 1.0)

    def leaveEvent(self, event):
        self.sp.go("hover", 0.0)
        self.sp.go("scale", 1.0)

    def mousePressEvent(self, event):
        self.sp.go("scale", 0.92)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self.sp.go("scale", 1.0)
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = self.sp.get("scale")
        center = QPointF(self.rect().center()) + QPointF(0.5, 0.5)
        p.translate(center)
        p.scale(scale, scale)
        p.translate(-center)

        rect = QRectF(self.rect()).adjusted(5, 4, -5, -6)
        paint_glass_button(p, rect, self.sp.get("hover"), False,
                           1.0 - min(1.0, (scale - 0.92) / 0.08))

        a = 2.6 * (2 * self.sp.get("flip") - 1)   # вниз -> вверх
        c = rect.center()
        p.setPen(QPen(TEXT, 2.0, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolyline([QPointF(c.x() - 5.5, c.y() + a),
                        QPointF(c.x(), c.y() - a),
                        QPointF(c.x() + 5.5, c.y() + a)])


class GlassSlider(QWidget):
    valueChanged = Signal(int)
    HALF = 18

    def __init__(self, minimum, maximum, default):
        super().__init__()
        self.minimum = minimum
        self.maximum = maximum
        self.default = default
        self._value = default
        self.setFixedHeight(32)
        self.setMinimumWidth(80)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sp = Springs(460, 34, self)
        self.sp.add("pos", default)
        self.sp.add("press", 0.0)
        self.sp.changed.connect(self.update)

    def value(self):
        return self._value

    def setValue(self, value, animate=True, emit=False):
        value = max(self.minimum, min(self.maximum, int(round(value))))
        self._value = value
        self.sp.go("pos", value, jump=not animate)
        if emit:
            self.valueChanged.emit(value)

    def _x(self, value):
        ratio = (value - self.minimum) / (self.maximum - self.minimum)
        return self.HALF + ratio * (self.width() - 2 * self.HALF)

    def _drag(self, event):
        span = max(1, self.width() - 2 * self.HALF)
        ratio = max(0.0, min(1.0, (event.position().x() - self.HALF) / span))
        value = round(self.minimum + ratio * (self.maximum - self.minimum))
        if value != self._value:
            self._value = value
            self.sp.go("pos", value, jump=True)
            self.valueChanged.emit(value)

    def mousePressEvent(self, event):
        self.sp.go("press", 1.0)
        self._drag(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._drag(event)

    def mouseReleaseEvent(self, event):
        self.sp.go("press", 0.0)

    def mouseDoubleClickEvent(self, event):
        self.setValue(self.default, animate=True, emit=True)

    def paintEvent(self, event):
        p = QPainter(self)
        if not self.isEnabled():
            p.setOpacity(0.38)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cy = self.height() / 2
        x = self._x(self.sp.get("pos"))

        track = QRectF(self.HALF, cy - 2, self.width() - 2 * self.HALF, 4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.slider_track)
        p.drawRoundedRect(track, 2, 2)

        origin = 0 if self.minimum < 0 < self.maximum else self.minimum
        x0 = self._x(origin)
        left, right = sorted((x0, x))
        if right - left > 0.5:
            p.setBrush(ACCENT)
            p.drawRoundedRect(QRectF(left, cy - 2, right - left, 4), 2, 2)

        press = self.sp.get("press")
        tw, th = 30 + 10 * press, 20 + 4 * press
        thumb = QRectF(x - tw / 2, cy - th / 2, tw, th)
        for i in range(4):
            p.setBrush(QColor(0, 0, 0, max(0, T.thumb_shadow - i * 5)))
            p.drawRoundedRect(thumb.adjusted(-i, -i + 1.5, i, i + 1.5),
                              th / 2 + i, th / 2 + i)
        p.setBrush(T.thumb_fill)
        p.drawRoundedRect(thumb, th / 2, th / 2)
        p.setPen(QPen(T.thumb_outline, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(thumb.adjusted(0.5, 0.5, -0.5, -0.5),
                          th / 2, th / 2)


class GlassCombo(QComboBox):
    def __init__(self):
        super().__init__()
        view = QListView()
        view.viewport().setAutoFillBackground(False)
        self.setView(view)

        popup = view.window()
        popup.setWindowFlags(Qt.WindowType.Popup
                             | Qt.WindowType.FramelessWindowHint
                             | Qt.WindowType.NoDropShadowWindowHint)
        popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        popup.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        popup.setObjectName("comboPopup")
        self.setMaxVisibleItems(12)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(40)
        self.apply_theme()

    def apply_theme(self):
        """Перекрашивает выпадающий список под текущую тему."""
        c = T.css
        view = self.view()
        view.setStyleSheet(
            "QListView { background: transparent; border: none; "
            "outline: 0; padding: 6px; }"
            "QListView::item { padding: 7px 12px; border-radius: 9px; "
            f"color: {c['text']}; }}"
            f"QListView::item:hover {{ background: {c['popup_hover']}; }}"
            f"QListView::item:selected {{ background: {c['popup_sel']}; "
            f"color: {c['text']}; }}")
        view.window().setStyleSheet(
            f"#comboPopup {{ background: {c['popup_bg']}; "
            f"border: 1px solid {c['popup_border']}; border-radius: 16px; }}")

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        if not self.isEnabled():
            p.setOpacity(0.42)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(T.combo_arrow, 1.8,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        cx, cy = self.width() - 22, self.height() / 2
        p.drawPolyline([QPointF(cx - 5, cy - 2), QPointF(cx, cy + 3),
                        QPointF(cx + 5, cy - 2)])


class PhotoList(QListWidget):
    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Left:
            self.setCurrentRow(max(0, self.currentRow() - 1))
        elif key == Qt.Key.Key_Right:
            self.setCurrentRow(min(self.count() - 1, self.currentRow() + 1))
        else:
            super().keyPressEvent(event)


class ThinProgress(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(4)
        self.sp = Springs(180, 24, self)
        self.sp.add("v", 0.0)
        self.sp.changed.connect(self.update)

    def set_value(self, value, animate=True):
        self.sp.go("v", max(0.0, min(100.0, value)), jump=not animate)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.track_fill)
        p.drawRoundedRect(QRectF(self.rect()), 2, 2)
        width = self.width() * self.sp.get("v") / 100
        if width > 1:
            p.setBrush(ACCENT)
            p.drawRoundedRect(QRectF(0, 0, width, 4), 2, 2)


class Separator(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedWidth(1)

    def paintEvent(self, event):
        QPainter(self).fillRect(self.rect(), T.sep)


class MmField(QLineEdit):
    """Поле размера. Значение хранится в мм, а показывается в выбранных
    единицах. Колесо мыши и стрелки меняют на шаг единицы (Shift — ×10)."""

    valueEdited = Signal()

    def __init__(self, value=0.0, signed=False):
        super().__init__()
        self._mm = value
        self.signed = signed
        self.setFixedHeight(40)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pattern = (r"^-?\d{0,5}([.,]\d{0,3})?$" if signed
                   else r"^\d{0,5}([.,]\d{0,3})?$")
        self.setValidator(QRegularExpressionValidator(
            QRegularExpression(pattern), self))
        self.refresh_text()
        self.textEdited.connect(self._on_text)

    def refresh_text(self):
        if self._mm is not None:
            self.setText(fmt_mm(self._mm))

    def _on_text(self, text):
        try:
            self._mm = float(text.replace(",", ".").strip()) * unit_factor()
        except ValueError:
            self._mm = None
        self.valueEdited.emit()

    def setValue(self, value_mm):
        self._mm = value_mm
        self.refresh_text()

    def value(self):
        return self._mm

    def step(self, delta):
        step = delta * unit_step() * unit_factor()
        value = round((self._mm or 0.0) + step, 4)
        self._mm = value if self.signed else max(0.0, value)
        self.refresh_text()
        self.valueEdited.emit()

    def wheelEvent(self, event):
        if self.hasFocus():
            self.step(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
        else:
            event.ignore()

    def keyPressEvent(self, event):
        big = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if event.key() == Qt.Key.Key_Up:
            self.step(10 if big else 1)
        elif event.key() == Qt.Key.Key_Down:
            self.step(-10 if big else -1)
        else:
            super().keyPressEvent(event)


def draw_fx_icon(p, key, center, size, color):
    """Линейные значки параметров эффекта (как в редакторах фото)."""
    u = size / 24.0

    def pt(x, y):
        return QPointF(center.x() + (x - 12) * u, center.y() + (y - 12) * u)

    def box(x, y, w, h):
        return QRectF(center.x() + (x - 12) * u, center.y() + (y - 12) * u,
                      w * u, h * u)

    def faded(alpha):
        c = QColor(color)
        c.setAlpha(alpha)
        return c

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(color, 1.7 * u, Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)

    if key == "strength":                      # три столбика
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        for x, h in ((4.5, 6), (10.4, 10), (16.3, 14)):
            p.drawRoundedRect(box(x, 19 - h, 3.2, h), 1.2 * u, 1.2 * u)
    elif key == "brightness":                  # солнце
        p.drawEllipse(pt(12, 12), 4.2 * u, 4.2 * u)
        for k in range(8):
            a = k * math.pi / 4
            p.drawLine(pt(12 + 7.2 * math.cos(a), 12 + 7.2 * math.sin(a)),
                       pt(12 + 10 * math.cos(a), 12 + 10 * math.sin(a)))
    elif key == "contrast":                    # круг, половина закрашена
        p.drawEllipse(pt(12, 12), 8.5 * u, 8.5 * u)
        half = QPainterPath()
        half.moveTo(pt(12, 3.5))
        half.arcTo(box(3.5, 3.5, 17, 17), 90, -180)
        half.closeSubpath()
        p.setBrush(color)
        p.drawPath(half)
    elif key == "saturation":                  # капля
        drop = QPainterPath()
        drop.moveTo(pt(12, 3))
        drop.cubicTo(pt(12, 3), pt(5.5, 10), pt(5.5, 15))
        drop.cubicTo(pt(5.5, 18.8), pt(8.4, 21), pt(12, 21))
        drop.cubicTo(pt(15.6, 21), pt(18.5, 18.8), pt(18.5, 15))
        drop.cubicTo(pt(18.5, 10), pt(12, 3), pt(12, 3))
        p.drawPath(drop)
    elif key == "warmth":                      # термометр
        p.drawRoundedRect(box(10.2, 3, 3.6, 12.5), 1.8 * u, 1.8 * u)
        p.setBrush(color)
        p.drawEllipse(pt(12, 17.5), 3.6 * u, 3.6 * u)
        p.drawLine(pt(12, 8), pt(12, 16))
    elif key == "tint":                        # два пересекающихся круга
        p.drawEllipse(pt(9, 12), 5 * u, 5 * u)
        p.drawEllipse(pt(15, 12), 5 * u, 5 * u)
    elif key == "fade":                        # линии, уходящие в прозрачность
        for y, alpha in ((7, 255), (12, 150), (17, 70)):
            p.setPen(QPen(faded(alpha), 1.9 * u, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap))
            p.drawLine(pt(4.5, y), pt(19.5, y))
    elif key == "softness":                    # расходящиеся круги
        p.setPen(QPen(faded(60), 1.5 * u))
        p.drawEllipse(pt(12, 12), 9.5 * u, 9.5 * u)
        p.setPen(QPen(faded(120), 1.5 * u))
        p.drawEllipse(pt(12, 12), 6.5 * u, 6.5 * u)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(pt(12, 12), 3.4 * u, 3.4 * u)
    elif key == "grain":                       # точки
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        for x, y in ((6, 6), (12, 5), (18, 7), (8, 11), (15, 12), (5, 16),
                     (11, 16), (18, 17), (13, 20), (7, 20)):
            p.drawEllipse(pt(x, y), 1.3 * u, 1.3 * u)
    elif key == "vignette":                    # кадр с затемнёнными углами
        p.drawRoundedRect(box(3, 5, 18, 14), 3.5 * u, 3.5 * u)
        p.setPen(QPen(faded(130), 1.5 * u))
        p.drawEllipse(pt(12, 12), 5.2 * u, 3.6 * u)
    p.restore()


class EffectStrip(QWidget):
    """Лента чипов. Как фильтры в камере iOS: первый клик выбирает чип
    (он обводится рамкой и получает значок настроек), второй клик по
    выбранному чипу открывает настройки. Звёздочка — «в избранное»."""

    selected = Signal(object)
    favToggled = Signal(object)
    editRequested = Signal(object)

    CHIP_H = 34
    GAP = 8

    TILE_W = 78
    CARD_W, CARD_H = 56, 68
    ICON_W = 52

    def __init__(self, stars=True, ring=True, tiles=False, icons=False):
        super().__init__()
        self.stars = stars      # звёздочка избранного и значок настроек
        self.ring = ring        # выбранный чип обводится рамкой
        self.tiles = tiles      # плитки с мини-полароидом вместо текста
        self.icons = icons      # круглые значки параметров с подписью
        self.thumbs = {}
        self.marks = set()      # параметры, изменённые относительно заводских
        self.setFixedHeight(104 if tiles else (66 if icons else 46))
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.entries = []
        self.active = None
        self.favs = set()
        self.hover = -1
        self.scroll = 0.0
        self._target = 0.0
        self._total = 0.0
        self._press = None
        self._moved = False
        self.sp = Springs(300, 30, self)
        self.sp.add("scroll", 0.0)
        self.sp.changed.connect(self._on_scroll)

    # ---------- данные ----------

    def set_entries(self, entries, active, favs=()):
        self.entries = list(entries)
        self.active = active
        self.favs = set(favs)
        self._layout()
        self._clamp()
        self.update()

    def set_thumbs(self, thumbs):
        self.thumbs = dict(thumbs)
        self.update()

    def set_marks(self, marks):
        self.marks = set(marks)
        self.update()

    def set_active(self, eid):
        self.active = eid
        rects = self._layout()
        for (entry_id, _), rect in zip(self.entries, rects):
            if entry_id == eid:
                target = self._target
                if rect.left() - 8 < target:
                    target = rect.left() - 8
                elif rect.right() + 8 > target + self.width():
                    target = rect.right() + 8 - self.width()
                self._go(target)
                break
        self.update()

    # ---------- геометрия ----------

    def _has_gear(self, eid):
        return self.stars and eid is not None and eid == self.active

    def _layout(self):
        if self.tiles or self.icons:
            step = self.TILE_W if self.tiles else self.ICON_W
            gap = 4 if self.tiles else 2
            x = 4.0
            rects = []
            for _ in self.entries:
                rects.append(QRectF(x, 4, step, self.height() - 8))
                x += step + gap
            self._total = x
            return rects

        metrics = self.fontMetrics()
        x = 4.0
        rects = []
        for eid, name in self.entries:
            width = metrics.horizontalAdvance(name) + 32
            if self.stars and eid is not None:
                width += 26
            if self._has_gear(eid):
                width += 24
            rects.append(QRectF(x, 6, width, self.CHIP_H))
            x += width + self.GAP
        self._total = x - self.GAP + 4
        return rects

    def _max_scroll(self):
        return max(0.0, self._total - self.width())

    def _clamp(self):
        self._target = max(0.0, min(self._max_scroll(), self._target))
        self.scroll = max(0.0, min(self._max_scroll(), self.scroll))

    def _go(self, target, jump=False):
        self._target = max(0.0, min(self._max_scroll(), target))
        self.sp.go("scroll", self._target, jump=jump)

    def _on_scroll(self):
        self.scroll = self.sp.get("scroll")
        self.update()

    def resizeEvent(self, event):
        self._layout()
        self._clamp()
        super().resizeEvent(event)

    def _card_rect(self, rect):
        return QRectF(rect.center().x() - self.CARD_W / 2, rect.y() + 6,
                      self.CARD_W, self.CARD_H)

    def _hit(self, pos):
        x = pos.x() + self.scroll
        for index, rect in enumerate(self._layout()):
            if rect.contains(QPointF(x, pos.y())):
                eid = self.entries[index][0]
                if self.tiles:
                    card = self._card_rect(rect)
                    dx = x - (card.right() - 9)
                    dy = pos.y() - (card.top() + 9)
                    star = (eid is not None and dx * dx + dy * dy <= 13 * 13)
                else:
                    star = (self.stars and eid is not None
                            and x > rect.right() - 30)
                return index, star
        return -1, False

    # ---------- рисование ----------

    def _draw_star(self, p, center, filled, color=None, scale=1.0):
        color = color or TEXT
        path = QPainterPath()
        for k in range(10):
            angle = -math.pi / 2 + k * math.pi / 5
            radius = (7.5 if k % 2 == 0 else 3.2) * scale
            point = QPointF(center.x() + radius * math.cos(angle),
                            center.y() + radius * math.sin(angle))
            if k == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        path.closeSubpath()
        if filled:
            p.setBrush(color)
            p.setPen(QPen(color, 1.0, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        else:
            soft = QColor(color)
            soft.setAlpha(200)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(soft, 1.4, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)

    def _draw_tune_icon(self, p, center, color=None, scale=1.0):
        """Значок настроек: две линии с ползунками."""
        color = color or TEXT
        p.setPen(QPen(color, 1.6 * scale, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for dy, knob in ((-3.5, -2.5), (3.5, 2.5)):
            y = center.y() + dy * scale
            p.drawLine(QPointF(center.x() - 6.5 * scale, y),
                       QPointF(center.x() + 6.5 * scale, y))
        p.setBrush(color)
        for dy, knob in ((-3.5, -2.5), (3.5, 2.5)):
            p.drawEllipse(QPointF(center.x() + knob * scale,
                                  center.y() + dy * scale),
                          2.3 * scale, 2.3 * scale)

    def _paint_icon(self, p, index, key, name, rect):
        """Круглая кнопка-значок параметра с подписью и точкой «изменён»."""
        active = key == self.active
        size = 38
        circle = QRectF(rect.center().x() - size / 2, rect.y() + 3,
                        size, size)
        paint_glass_button(p, circle, 1.0 if index == self.hover else 0.0,
                           active)
        color = T.btn_primary_text if active else TEXT
        draw_fx_icon(p, key, circle.center(), 22, color)

        if key in self.marks:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawEllipse(QPointF(circle.right() - 5, circle.top() + 5),
                          2.6, 2.6)

        font = QFont(self.font())
        font.setPixelSize(10)
        p.setFont(font)
        p.setPen(TEXT if active else SECONDARY)
        label_rect = QRectF(rect.x(), circle.bottom() + 4, rect.width(), 14)
        text = p.fontMetrics().elidedText(
            name, Qt.TextElideMode.ElideRight, int(label_rect.width()))
        p.drawText(label_rect, Qt.AlignmentFlag.AlignHCenter
                   | Qt.AlignmentFlag.AlignVCenter, text)

    def _paint_tile(self, p, index, eid, name, rect):
        """Плитка: мини-полароид с эффектом на фото и подпись под ним."""
        active = eid == self.active
        hovered = index == self.hover

        if active or hovered:
            bg = QColor(T.btn_fill)
            bg.setAlpha(70 if active else 40)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(rect, 16, 16)

        card = self._card_rect(rect)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(4):
            p.setBrush(QColor(0, 0, 0, int(T.card_shadow * 0.6 * (1 - i / 4))))
            p.drawRoundedRect(card.adjusted(-i, -i + 2, i, i + 2),
                              3 + i, 3 + i)
        p.setBrush(QColor(255, 255, 255))
        p.drawRoundedRect(card, 3, 3)

        photo = QRectF(card.x() + 4, card.y() + 4, card.width() - 8,
                       card.width() - 8)
        image = self.thumbs.get(eid)
        if image is not None:
            p.drawImage(photo, image)
        else:
            p.setBrush(QColor(200, 200, 204))
            p.drawRect(photo)

        if active:
            p.setPen(QPen(TEXT, 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(card.adjusted(-3, -3, 3, 3), 6, 6)

        if eid is not None:
            white = QColor(255, 255, 255)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 120))
            star_c = QPointF(card.right() - 9, card.top() + 9)
            p.drawEllipse(star_c, 8.5, 8.5)
            self._draw_star(p, star_c, eid in self.favs, white, 0.72)
            if active:
                gear_c = QPointF(card.left() + 9, card.top() + 9)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(0, 0, 0, 120))
                p.drawEllipse(gear_c, 8.5, 8.5)
                self._draw_tune_icon(p, gear_c, white, 0.62)

        font = QFont(self.font())
        font.setPixelSize(11)
        p.setFont(font)
        p.setPen(TEXT if active else SECONDARY)
        label_rect = QRectF(rect.x() + 2, card.bottom() + 6,
                            rect.width() - 4, 16)
        text = p.fontMetrics().elidedText(
            name, Qt.TextElideMode.ElideRight, int(label_rect.width()))
        p.drawText(label_rect, Qt.AlignmentFlag.AlignHCenter
                   | Qt.AlignmentFlag.AlignVCenter, text)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rects = self._layout()
        p.translate(-self.scroll, 0)

        for index, ((eid, name), rect) in enumerate(zip(self.entries, rects)):
            if (rect.right() - self.scroll < -10
                    or rect.left() - self.scroll > self.width() + 10):
                continue
            if self.tiles:
                self._paint_tile(p, index, eid, name, rect)
                continue
            if self.icons:
                self._paint_icon(p, index, eid, name, rect)
                continue
            active = eid == self.active
            hover = 1.0 if index == self.hover else 0.0
            filled = active and not self.ring
            paint_glass_button(p, rect, hover, filled)

            if active and self.ring:
                p.setPen(QPen(TEXT, 2.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0),
                                  rect.height() / 2, rect.height() / 2)

            left = rect.x() + 16
            if self._has_gear(eid):
                self._draw_tune_icon(p, QPointF(rect.x() + 22,
                                                rect.center().y()))
                left += 24
            right = rect.right() - 16 - (
                26 if self.stars and eid is not None else 0)

            p.setPen(T.btn_primary_text if filled else TEXT)
            p.drawText(QRectF(left, rect.y(), right - left, rect.height()),
                       Qt.AlignmentFlag.AlignVCenter
                       | Qt.AlignmentFlag.AlignLeft, name)
            if self.stars and eid is not None:
                self._draw_star(p, QPointF(rect.right() - 20,
                                           rect.center().y()),
                                eid in self.favs)

    # ---------- мышь ----------

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._press = (event.position(), self.scroll)
        self._moved = False

    def mouseDoubleClickEvent(self, event):
        # быстрый второй клик считается обычным кликом
        self.mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._press is not None and (event.buttons()
                                        & Qt.MouseButton.LeftButton):
            start, base = self._press
            dx = pos.x() - start.x()
            if abs(dx) > 5:
                self._moved = True
            if self._moved:
                self._go(base - dx, jump=True)
            return
        index, _ = self._hit(pos)
        if index != self.hover:
            self.hover = index
            self.update()
        if index >= 0:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()

    def mouseReleaseEvent(self, event):
        press, moved = self._press, self._moved
        self._press = None
        self._moved = False
        if press is None or moved:
            return
        index, star = self._hit(event.position())
        if index < 0:
            return
        eid = self.entries[index][0]
        if star:
            self.favToggled.emit(eid)
        elif self.stars and eid is not None and eid == self.active:
            self.editRequested.emit(eid)       # второй клик — настройки
        else:
            self.selected.emit(eid)

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.angleDelta().x()
        self._go(self._target - delta * 0.8)
        event.accept()

    def leaveEvent(self, event):
        self.hover = -1
        self.unsetCursor()
        self.update()


class EffectEditor(QWidget):
    """Настройки эффекта прямо на месте ленты (как в камере iOS):
    параметры слева, ползунок выбранного параметра, «Сбросить» и «Готово»."""

    changed = Signal(object, object)
    closed = Signal()

    LABELS = {"strength": "Сила", "brightness": "Яркость",
              "contrast": "Контраст", "saturation": "Насыщ.",
              "warmth": "Тепло", "tint": "Оттенок", "fade": "Выцвет.",
              "softness": "Мягкость", "grain": "Зерно",
              "vignette": "Виньетка"}

    def __init__(self):
        super().__init__()
        self.eid = None
        self.params = {}
        self.defaults = {}
        self.key = FX_KEYS[0][0]

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)

        left = QVBoxLayout()
        left.setSpacing(2)
        self.keys_strip = EffectStrip(stars=False, ring=False, icons=True)
        self.keys_strip.set_entries(
            [(k, self.LABELS[k]) for k, *_ in FX_KEYS], self.key)
        self.slider = GlassSlider(0, 100, 0)
        self.value = label("0", "value")
        self.value.setFixedWidth(40)
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight
                                | Qt.AlignmentFlag.AlignVCenter)
        slider_row = QHBoxLayout()
        slider_row.setSpacing(8)
        slider_row.addWidget(self.slider, 1)
        slider_row.addWidget(self.value)
        left.addWidget(self.keys_strip)
        left.addLayout(slider_row)

        buttons = QVBoxLayout()
        buttons.setSpacing(6)
        self.reset_button = GlassButton("Сбросить")
        self.reset_button.setFixedWidth(116)
        self.done_button = GlassButton("Готово", primary=True)
        self.done_button.setFixedWidth(116)
        buttons.addWidget(self.reset_button)
        buttons.addWidget(self.done_button)

        row.addLayout(left, 1)
        row.addLayout(buttons)

        self.keys_strip.selected.connect(self.select_key)
        self.slider.valueChanged.connect(self.on_slider)
        self.reset_button.clicked.connect(self.reset)
        self.done_button.clicked.connect(self.closed.emit)

    def _update_marks(self):
        self.keys_strip.set_marks(
            {k for k, v in self.params.items()
             if v != self.defaults.get(k)})

    def open(self, eid, params, defaults):
        self.eid = eid
        self.params = dict(params)
        self.defaults = dict(defaults)
        self.select_key(self.key)
        self._update_marks()

    def select_key(self, key):
        if key not in self.params:
            return
        self.key = key
        for name, _, low, high, _ in FX_KEYS:
            if name == key:
                self.slider.minimum = low
                self.slider.maximum = high
                break
        self.slider.default = self.defaults[key]
        self.slider.setValue(self.params[key], animate=False)
        self.value.setText(str(self.params[key]))
        self.keys_strip.set_active(key)

    def on_slider(self, value):
        self.params[self.key] = int(value)
        self.value.setText(str(int(value)))
        self._update_marks()
        self.changed.emit(self.eid, dict(self.params))

    def reset(self):
        self.params = dict(self.defaults)
        self.select_key(self.key)
        self._update_marks()
        self.changed.emit(self.eid, dict(self.params))


# ============================================================
# ПРЕДПРОСМОТР
# ============================================================

class Item:
    def __init__(self, path):
        self.path = path
        self.h = 0
        self.v = 0
        self.zoom = 100
        self.caption = ""
        self.layout = list(DEFAULT_LAYOUT)
        self.orientation = "portrait"
        self.src = None
        self.back = None
        self.auto = (0, 0)
        self.rot = 0
        self.failed = False
        self.error = ""
        self.favorite = False
        self.adjust = dict(ADJUST_DEFAULTS)


class Preview(QWidget):
    cropEdited = Signal(int, int)
    zoomEdited = Signal(int)
    captionSizeEdited = Signal(int)
    rotateRequested = Signal()
    editStarted = Signal(str)
    addRequested = Signal()

    GEO = ("w", "h", "l", "t", "pw", "ph")

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)

        self.item = None
        self.style = None
        self.font_path = None

        self.geo = Springs(280, 30, self)
        for name in self.GEO:
            self.geo.add(name, 1.0)
        self.crop = Springs(560, 44, self)
        for name, value in (("h", 0), ("v", 0), ("z", 100)):
            self.crop.add(name, value)
        self.fx = Springs(380, 30, self)
        for name in ("fade", "dim", "hint", "rhover", "rpress"):
            self.fx.add(name, 0.0)

        for springs in (self.geo, self.crop, self.fx):
            springs.changed.connect(self.update)

        self._caption_cache = {}
        self._watermark_cache = {}
        self._photo_rect = QRectF()
        self._caption_rect = QRectF()
        self._card_rect = QRectF()
        self._pan = None
        self._drag = None
        self._caption_hover = False
        self._add_rect = QRectF()
        self._add_hover = False
        self._compare_rect = QRectF()
        self._compare = False
        self._compare_hover = False
        self._rot_pressed = False
        self.hints_enabled = True
        self.watermark_text = ""
        self.watermark_position = "br"
        self.watermark_opacity = WATERMARK_OPACITY_DEFAULT
        self.fx_item = None
        self.fx_image = None
        self.fx_params = None

    # ---------- данные ----------

    def set_style(self, style, animate=True):
        self.style = style
        values = {"w": style.w, "h": style.h, "l": style.left,
                  "t": style.top, "pw": style.pw, "ph": style.ph}
        jump = not animate or self.item is None
        for name, value in values.items():
            self.geo.go(name, value, jump=jump)
        self.update()

    def set_item(self, item, style, animate_geometry=False):
        first = self.item is None
        self.item = item
        self._caption_hover = False
        self._add_hover = False
        self._add_rect = QRectF()
        self._compare = False
        self._compare_hover = False
        self._compare_rect = QRectF()
        self.unsetCursor()
        self.set_style(style, animate=animate_geometry and not first)
        self.set_crop(item.h, item.v, item.zoom, jump=True)
        self.fx.go("fade", 0.0, jump=True)
        self.fx.go("fade", 1.0)

    def set_effect(self, item, image, params):
        """Картинка с цветовой частью эффекта для текущего фото."""
        if item is not self.fx_item or image is None:
            self._compare = False
        self.fx_item = item
        self.fx_image = image
        self.fx_params = params
        self.update()

    def _paint_vignette(self, p, photo, item):
        params = self.fx_params
        if not params or self.fx_item is not item:
            return
        amount = params["vignette"] / 100 * params["strength"] / 100
        if amount <= 0:
            return
        p.save()
        p.translate(photo.center())
        p.scale(photo.width(), photo.height())
        grad = QRadialGradient(QPointF(0, 0), 0.7071)
        grad.setColorAt(0.0, QColor(0, 0, 0, 0))
        grad.setColorAt(0.45, QColor(0, 0, 0, 0))
        grad.setColorAt(1.0, QColor(0, 0, 0, int(255 * 0.75 * amount)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawRect(QRectF(-0.5, -0.5, 1.0, 1.0))
        p.restore()

    def set_crop(self, h, v, z, jump=False):
        self.crop.go("h", h, jump=jump)
        self.crop.go("v", v, jump=jump)
        self.crop.go("z", z, jump=jump)

    def flash_hint(self, ms=3000):
        self.fx.go("hint", 1.0)
        QTimer.singleShot(ms, lambda: self.fx.go("hint", 0.0))

    # ---------- подпись ----------

    def _caption_image(self):
        item = self.item
        if not item or not item.caption.strip() or not self.font_path:
            return None
        st = self.style
        font_px = max(8, round(st.w * CAPTION_REF_K * item.layout[2]))
        key = (item.caption, self.font_path, font_px, st.w)
        if key not in self._caption_cache:
            if len(self._caption_cache) > 80:
                self._caption_cache.clear()
            image = render_caption(item.caption.strip(), self.font_path,
                                   font_px, st.w * CAPTION_REF_K * 0.92)
            self._caption_cache[key] = (
                pil_rgba_to_qimage(image) if image is not None else None)
        return self._caption_cache[key]

    def _watermark_image(self):
        """Водяной знак тем же шрифтом и цветом, что и при экспорте."""
        mark = self.watermark_text.strip()
        if not mark or not self.font_path or self.style is None:
            return None
        st = self.style
        alpha = watermark_alpha(self.watermark_opacity)
        key = (mark, self.font_path, st.w, alpha)
        if key not in self._watermark_cache:
            if len(self._watermark_cache) > 40:
                self._watermark_cache.clear()
            font_px = max(8, round(st.w * CAPTION_REF_K * 0.035))
            max_width = st.w * CAPTION_REF_K * 0.75
            while (font_px > 6
                   and get_font(self.font_path, font_px).getlength(mark)
                   > max_width):
                font_px -= 1
            font = get_font(self.font_path, font_px)
            bbox = font.getbbox(mark)
            stroke = max(1, round(font_px * 0.04))
            width = max(1, bbox[2] - bbox[0] + 2 * stroke)
            height = max(1, bbox[3] - bbox[1] + 2 * stroke)
            image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            ImageDraw.Draw(image).text(
                (stroke - bbox[0], stroke - bbox[1]), mark, font=font,
                fill=(45, 45, 45, alpha), stroke_width=stroke,
                stroke_fill=(255, 255, 255, int(alpha * 0.8)))
            self._watermark_cache[key] = pil_rgba_to_qimage(image)
        return self._watermark_cache[key]

    # ---------- рисование ----------

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing
                         | QPainter.RenderHint.SmoothPixmapTransform)

        item = self.item
        if item is None or item.src is None or self.style is None:
            W, H = max(1, self.width()), max(1, self.height())
            self._add_rect = QRectF()
            if H >= 165:
                center = QPointF(W / 2, H / 2 - 57)
                self._add_rect = QRectF(center.x() - 23, center.y() - 23, 46, 46)
                if self._add_hover:
                    p.setPen(QPen(T.text, 1.8))
                    p.setBrush(QColor(255, 255, 255, 28) if T.dark
                               else QColor(0, 0, 0, 14))
                else:
                    p.setPen(QPen(SECONDARY, 1.7))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(center, 21, 21)
                p.drawLine(QPointF(center.x() - 7, center.y()),
                           QPointF(center.x() + 7, center.y()))
                p.drawLine(QPointF(center.x(), center.y() - 7),
                           QPointF(center.x(), center.y() + 7))
                title_font = QFont(self.font())
                title_font.setPixelSize(19)
                title_font.setWeight(QFont.Weight.DemiBold)
                p.setFont(title_font)
                p.setPen(T.text)
                p.drawText(QRectF(0, H / 2 - 18, W, 32),
                           Qt.AlignmentFlag.AlignHCenter
                           | Qt.AlignmentFlag.AlignTop,
                           "Добавьте фотографии")
                hint_font = QFont(self.font())
                hint_font.setPixelSize(12)
                p.setFont(hint_font)
                p.setPen(SECONDARY)
                p.drawText(QRectF(0, H / 2 + 17, W, 52),
                           Qt.AlignmentFlag.AlignHCenter
                           | Qt.TextFlag.TextWordWrap,
                           "Перетащите файлы или папку в окно\n"
                           "или нажмите «+»: фото или папка")
            else:
                p.setPen(SECONDARY)
                p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter,
                           "Добавьте фотографии")
            return

        g = self.geo.value
        W, H = self.width(), self.height()
        margin = 12
        k = max(0.2, min((W - 2 * margin) / g["w"],
                         (H - 2 * margin) / g["h"]))

        fade = max(0.0, min(1.0, self.fx.get("fade")))
        zoom_in = 0.965 + 0.035 * fade

        card_w, card_h = g["w"] * k, g["h"] * k
        card = QRectF((W - card_w) / 2, (H - card_h) / 2, card_w, card_h)
        photo = QRectF(card.x() + g["l"] * k, card.y() + g["t"] * k,
                       g["pw"] * k, g["ph"] * k)
        self._card_rect = card
        self._photo_rect = photo

        p.translate(W / 2, H / 2)
        p.scale(zoom_in, zoom_in)
        p.translate(-W / 2, -H / 2)
        p.setOpacity(fade)

        for i in range(8):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, int(T.card_shadow * (1 - i / 8))))
            p.drawRoundedRect(card.adjusted(-i, -i + 4, i, i + 4),
                              4 + i, 4 + i)
        p.setBrush(QColor(255, 255, 255))
        p.drawRoundedRect(card, 3, 3)

        using_fx = self.fx_image is not None and self.fx_item is item
        show_original = using_fx and self._compare
        src = item.src
        if using_fx and not show_original:
            src = self.fx_image
        bleed = BLEED_MM if self.style.borderless else 0.0
        cl, ct, cw, ch = trim_crop_rect(
            (src.width(), src.height()), g["pw"], g["ph"], bleed,
            self.crop.get("h"), self.crop.get("v"),
            max(100.0, self.crop.get("z")))

        dim = self.fx.get("dim")
        if dim > 0.01:
            scale = photo.width() / cw
            full = QRectF(photo.x() - cl * scale, photo.y() - ct * scale,
                          src.width() * scale, src.height() * scale)
            p.setOpacity(fade * 0.5 * dim)
            p.drawImage(full, src)
            p.setOpacity(fade)

        p.save()
        p.setClipRect(photo)
        p.drawImage(photo, src, QRectF(cl, ct, cw, ch))
        if not show_original:
            self._paint_vignette(p, photo, item)
        p.restore()

        if dim > 0.01:
            p.setPen(QPen(QColor(255, 255, 255, int(230 * dim)), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(photo)

        self._caption_rect = QRectF()
        caption = self._caption_image()
        if caption is not None:
            s = k / CAPTION_REF_K
            cw_px, ch_px = caption.width() * s, caption.height() * s
            cx = card.x() + self.item.layout[0] * card_w
            cy = card.y() + self.item.layout[1] * card_h
            target = QRectF(cx - cw_px / 2, cy - ch_px / 2, cw_px, ch_px)
            p.drawImage(target, caption)
            self._caption_rect = target.adjusted(-8, -8, 8, 8)
            if self._caption_hover or self._drag is not None:
                p.setPen(QPen(QColor(28, 28, 30, int(150 * fade)), 1,
                              Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(self._caption_rect, 6, 6)

        mark = self.watermark_text.strip()
        if mark and self.font_path:
            mark_image = self._watermark_image()
            if mark_image is not None:
                mark_margin = max(4.0, self.style.w * k * 0.035)
                mark_offset = bleed * k
                area_x = card.x() + mark_offset
                area_y = card.y() + mark_offset
                area_w, area_h = self.style.w * k, self.style.h * k
                mark_w = mark_image.width() * area_w / (
                    self.style.w * CAPTION_REF_K)
                mark_h = mark_image.height() * area_w / (
                    self.style.w * CAPTION_REF_K)
                pos = normalize_watermark_position(self.watermark_position)
                if pos == "center":
                    mark_x = area_x + (area_w - mark_w) / 2
                    mark_y = area_y + (area_h - mark_h) / 2
                else:
                    vertical, horizontal = pos[0], pos[1]
                    if horizontal == "l":
                        mark_x = area_x + mark_margin
                    elif horizontal == "c":
                        mark_x = area_x + (area_w - mark_w) / 2
                    else:
                        mark_x = area_x + area_w - mark_margin - mark_w
                    if vertical == "t":
                        mark_y = area_y + mark_margin
                    else:
                        mark_y = area_y + area_h - mark_margin - mark_h
                if fade > 0.001:
                    p.save()
                    p.setOpacity(fade)
                    p.drawImage(QRectF(mark_x, mark_y, mark_w, mark_h),
                                mark_image)
                    p.restore()

        hint = self.fx.get("hint")
        if hint > 0.01 and dim < 0.5 and self.hints_enabled:
            p.setOpacity(fade * min(1.0, hint))
            text = "Перетащите, чтобы сдвинуть"
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(text) + 28
            pill = QRectF(photo.center().x() - tw / 2,
                          photo.center().y() - 15, tw, 30)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.hint_bg)
            p.drawRoundedRect(pill, 15, 15)
            p.setPen(T.hint_fg)
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

        self._draw_compare_button(p)
        self._draw_rotate_button(p)

    ROT_R = 22

    def _compare_available(self):
        return (self.item is not None and self.fx_image is not None
                and self.fx_item is self.item)

    def _in_compare(self, pos):
        return (self._compare_available()
                and self._compare_rect.contains(pos))

    def _draw_compare_button(self, p):
        self._compare_rect = QRectF()
        if not self._compare_available():
            return
        r = QRectF(14, 14, 108, 34)
        self._compare_rect = r
        p.save()
        p.resetTransform()
        p.setOpacity(1.0)
        paint_glass_button(p, r, 1.0 if self._compare_hover else 0.0,
                           False, 0.0, pill=True)
        font = QFont(self.font())
        font.setPixelSize(11)
        p.setFont(font)
        p.setPen(TEXT)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                   "Эффект" if self._compare else "Оригинал")
        p.restore()

    def _rotate_center(self):
        return QPointF(self.width() - 16 - self.ROT_R,
                       self.height() - 16 - self.ROT_R)

    def _in_rotate(self, pos):
        c = self._rotate_center()
        return ((pos.x() - c.x()) ** 2 + (pos.y() - c.y()) ** 2
                <= (self.ROT_R + 2) ** 2)

    def _draw_rotate_button(self, p):
        p.resetTransform()
        p.setOpacity(1.0)
        c = self._rotate_center()
        hover = self.fx.get("rhover")
        press = self.fx.get("rpress")
        scale = 1.0 - 0.10 * press

        p.save()
        p.translate(c)
        p.scale(scale, scale)
        p.translate(-c.x(), -c.y())
        r = QRectF(c.x() - self.ROT_R, c.y() - self.ROT_R,
                   2 * self.ROT_R, 2 * self.ROT_R)
        paint_glass_button(p, r, hover, False, press, pill=True)

        cx, cy, rad = c.x(), c.y(), 8.5
        start, sweep = 40.0, 290.0     # градусы по часовой, от «12 часов»

        def on_circle(deg):
            a = math.radians(deg)
            return QPointF(cx + rad * math.sin(a), cy - rad * math.cos(a))

        arc = QPainterPath()
        arc.moveTo(on_circle(start))
        steps = 48
        for i in range(1, steps + 1):
            arc.lineTo(on_circle(start + sweep * i / steps))

        pen = QPen(TEXT, 2.0, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(arc)

        end_deg = start + sweep
        tip_base = on_circle(end_deg)
        a = math.radians(end_deg)
        tx, ty = math.cos(a), math.sin(a)        # касательная по часовой
        nx, ny = -ty, tx                         # нормаль
        head = QPainterPath()
        head.moveTo(QPointF(tip_base.x() + tx * 4.2, tip_base.y() + ty * 4.2))
        head.lineTo(QPointF(tip_base.x() - tx * 1.8 + nx * 3.8,
                            tip_base.y() - ty * 1.8 + ny * 3.8))
        head.lineTo(QPointF(tip_base.x() - tx * 1.8 - nx * 3.8,
                            tip_base.y() - ty * 1.8 - ny * 3.8))
        head.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(TEXT)
        p.drawPath(head)
        p.restore()

    # ---------- мышь ----------

    def _in_caption(self, pos):
        return (not self._caption_rect.isNull()
                and self._caption_rect.contains(pos))

    def _in_photo(self, pos):
        return self._photo_rect.contains(pos)

    def mousePressEvent(self, event):
        item = self.item
        if item is None or item.src is None:
            if (event.button() == Qt.MouseButton.LeftButton
                    and self._add_rect.contains(event.position())):
                self.addRequested.emit()
            return
        pos = event.position()

        if self._in_compare(pos):
            self._compare = not self._compare
            self.update()
            return

        if self._in_rotate(pos):
            self._rot_pressed = True
            self.fx.go("rpress", 1.0)
            return

        if self._in_caption(pos):
            self.editStarted.emit("caption_position")
            self._drag = (pos, item.layout[0], item.layout[1])
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return

        if self._in_photo(pos):
            self.editStarted.emit("crop")
            src = item.src
            g = self.geo.value
            bleed = BLEED_MM if self.style.borderless else 0.0
            _, _, cw, ch = trim_crop_rect(
                (src.width(), src.height()), g["pw"], g["ph"], bleed,
                item.h, item.v, item.zoom)
            scale = self._photo_rect.width() / cw
            # двигается вся область с вылетом, поэтому запас считаем по ней
            full_w = cw * (g["pw"] + 2 * bleed) / g["pw"]
            full_h = ch * (g["ph"] + 2 * bleed) / g["ph"]
            self._pan = (pos, item.h, item.v, scale,
                         max(0.0, src.width() - full_w),
                         max(0.0, src.height() - full_h))
            self.fx.go("dim", 1.0)
            self.fx.go("hint", 0.0)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        item = self.item
        pos = event.position()
        if item is None or item.src is None:
            over_add = self._add_rect.contains(pos)
            if over_add != self._add_hover:
                self._add_hover = over_add
                self.setCursor(Qt.CursorShape.PointingHandCursor if over_add
                               else Qt.CursorShape.ArrowCursor)
                self.update()
            return
        over_caption = (item is not None
                        and (self._drag is not None
                             or self._in_caption(pos)))
        if over_caption != self._caption_hover:
            self._caption_hover = over_caption
            self.update()
        over_compare = self._in_compare(pos)
        if over_compare != self._compare_hover:
            self._compare_hover = over_compare
            self.update()
        if over_compare and self._drag is None and self._pan is None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.fx.go("hint", 0.0)
            return

        if self._rot_pressed:
            return

        over_rotate = item is not None and self._in_rotate(pos)
        self.fx.go("rhover", 1.0 if over_rotate else 0.0)
        if over_rotate and self._drag is None and self._pan is None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.fx.go("hint", 0.0)
            return

        if self._drag is not None and item is not None:
            start, x0, y0 = self._drag
            card = self._card_rect
            item.layout[0] = max(0.05, min(0.95, x0 + (pos.x() - start.x())
                                           / card.width()))
            item.layout[1] = max(0.03, min(0.97, y0 + (pos.y() - start.y())
                                           / card.height()))
            self.update()
            return

        if self._pan is not None and item is not None:
            start, h0, v0, scale, avail_x, avail_y = self._pan
            if avail_x > 0.5:
                item.h = int(round(max(-100, min(
                    100, h0 - (pos.x() - start.x()) / scale
                    * 200 / avail_x))))
            if avail_y > 0.5:
                item.v = int(round(max(-100, min(
                    100, v0 - (pos.y() - start.y()) / scale
                    * 200 / avail_y))))
            self.crop.go("h", item.h, jump=True)
            self.crop.go("v", item.v, jump=True)
            self.cropEdited.emit(item.h, item.v)
            return

        if item is None:
            return
        if self._in_caption(pos):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.fx.go("hint", 0.0)
        elif self._in_photo(pos):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.fx.go("hint", 1.0)
        else:
            self.unsetCursor()
            self.fx.go("hint", 0.0)

    def mouseReleaseEvent(self, event):
        if self._rot_pressed:
            self._rot_pressed = False
            self.fx.go("rpress", 0.0)
            if self._in_rotate(event.position()):
                self.rotateRequested.emit()
            return
        self._drag = None
        self._pan = None
        self.fx.go("dim", 0.0)
        self.mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._caption_hover = False
        self._compare_hover = False
        if self._add_hover:
            self._add_hover = False
            self.unsetCursor()
            self.update()
        self.fx.go("hint", 0.0)
        self.fx.go("rhover", 0.0)
        self.update()

    def wheelEvent(self, event):
        item = self.item
        if item is None or item.src is None:
            return
        pos = event.position()
        direction = 1 if event.angleDelta().y() > 0 else -1

        if self._in_caption(pos):
            self.editStarted.emit("caption_size")
            size = max(20, min(120, round(item.layout[2] * 1000)
                               + 2 * direction))
            item.layout[2] = size / 1000
            self.captionSizeEdited.emit(size)
            self.update()
        elif self._in_photo(pos):
            self.editStarted.emit("crop_zoom")
            item.zoom = max(100, min(180, item.zoom + 5 * direction))
            self.crop.go("z", item.zoom)
            self.zoomEdited.emit(item.zoom)


# ============================================================
# ГЛАВНОЕ ОКНО
# ============================================================

def label(text, kind=None):
    original = text
    widget = QLabel(tr(text))
    if kind:
        widget.setObjectName(kind)
    bind_i18n(widget, original)
    return widget


class IntField(QLineEdit):
    """Целое число с шагом колесом и стрелками."""

    valueEdited = Signal()

    def __init__(self, value=1, low=1, high=99):
        super().__init__()
        self.low, self.high = low, high
        self.setFixedHeight(40)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setValidator(QRegularExpressionValidator(
            QRegularExpression(r"^\d{0,4}$"), self))
        self.setValue(value)
        self.textEdited.connect(lambda _: self.valueEdited.emit())

    def value(self):
        try:
            return max(self.low, min(self.high, int(self.text())))
        except ValueError:
            return self.low

    def setValue(self, value):
        self.setText(str(max(self.low, min(self.high, int(value)))))

    def wheelEvent(self, event):
        if self.hasFocus():
            self.setValue(self.value() + (1 if event.angleDelta().y() > 0
                                          else -1))
            self.valueEdited.emit()
            event.accept()
        else:
            event.ignore()


class PrintPreview(QWidget):
    """Лист в масштабе: настоящие карточки, линии реза, печатаемая область."""

    def __init__(self):
        super().__init__()
        self.plan = None
        self.image = None
        self.marks = False
        self.borderless = False
        self.note = ""
        self.setMinimumSize(300, 360)

    def set_state(self, plan, image, marks, borderless, note=""):
        self.plan, self.image = plan, image
        self.marks, self.borderless, self.note = marks, borderless, note
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), T.examples_bg)
        plan = self.plan
        if plan is None:
            p.setPen(T.examples_text2)
            p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter,
                       self.note)
            return
        sheet_w, sheet_h = plan["sheet"]
        area = QRectF(self.rect()).adjusted(20, 20, -20, -36)
        k = min(area.width() / sheet_w, area.height() / sheet_h)
        paper = QRectF(area.center().x() - sheet_w * k / 2,
                       area.center().y() - sheet_h * k / 2,
                       sheet_w * k, sheet_h * k)

        p.setPen(Qt.PenStyle.NoPen)
        for i in range(6):
            p.setBrush(QColor(0, 0, 0, int(T.card_shadow * (1 - i / 6))))
            p.drawRect(paper.adjusted(-i, -i + 2, i, i + 2))
        p.setBrush(QColor(255, 255, 255))
        p.drawRect(paper)

        if self.image is not None:
            p.drawImage(paper, self.image)
        else:
            p.setPen(QPen(QColor(120, 120, 128), 1))
            p.setBrush(QColor(236, 236, 240))
            for x, y in plan["positions"]:
                p.drawRect(QRectF(paper.x() + x * k, paper.y() + y * k,
                                  plan["w"] * k, plan["h"] * k))

        if not self.borderless:
            l, t, r, b = plan["printable"]
            if l > 0.05 or t > 0.05 or r < sheet_w - 0.05 or b < sheet_h - 0.05:
                dash = QPen(QColor(220, 60, 60), 1, Qt.PenStyle.DashLine)
                p.setPen(dash)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(QRectF(paper.x() + l * k, paper.y() + t * k,
                                  (r - l) * k, (b - t) * k))

        p.setPen(QPen(QColor(90, 90, 98), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for x, y in plan["positions"]:
            p.drawRect(QRectF(paper.x() + x * k, paper.y() + y * k,
                              plan["w"] * k, plan["h"] * k))

        if self.marks and plan["positions"]:
            xs, ys = cut_lines(plan)
            p.setPen(QPen(QColor(0, 0, 0), 1))
            top, bottom = plan["y0"], plan["y0"] + plan["grid_h"]
            left, right = plan["x0"], plan["x0"] + plan["grid_w"]
            for x in xs:
                for y0, y1 in ((top - 4, top - 1), (bottom + 1, bottom + 4)):
                    p.drawLine(QPointF(paper.x() + x * k, paper.y() + y0 * k),
                               QPointF(paper.x() + x * k, paper.y() + y1 * k))
            for y in ys:
                for x0, x1 in ((left - 4, left - 1), (right + 1, right + 4)):
                    p.drawLine(QPointF(paper.x() + x0 * k, paper.y() + y * k),
                               QPointF(paper.x() + x1 * k, paper.y() + y * k))

        p.setPen(T.examples_text2)
        p.drawText(QRectF(0, self.height() - 30, self.width(), 24),
                   Qt.AlignmentFlag.AlignCenter, self.note)


class PrintDialog(QDialog):
    """Печать: принтер, бумага, поля, раскладка, порядок и цвет.
    В Windows печатает напрямую через драйвер, без системного окна."""

    STATES = {"Idle": "готов", "Active": "печатает", "Aborted": "прерван",
              "Error": "ошибка"}
    BORDERLESS_WORDS = ("borderless", "без полей")
    # Драйверы могут округлять размеры по-разному: у L8050 обычная форма
    # 10 x 15 — 101.6 x 152.4 мм, а «10x15 Без полей» — 101.6 x 150.0 мм.
    BORDERLESS_TOLERANCE_MM = 3.5

    def __init__(self, parent, collect_jobs, font_path, has_current):
        super().__init__(parent)
        self.collect_jobs = collect_jobs
        self.font_path = font_path
        self.has_current = has_current
        self.papers = []
        self.printers = []
        self.specs = []
        self.sheet_index = 0
        self.printer = None
        self.printer_key = None
        self.driver_touched = False
        self.hw_cache = {}
        self.thumb_cache = {}
        self.native = None
        self.native_name = None
        self.native_caps = {"papers": [], "media": [], "resolutions": []}
        self.native_base_bytes = None
        self.dm_cache = {}
        self.eff_borderless = False     # реальный режим: с учётом автоподбора
        self._last_hw = (0.0, 0.0, 0.0, 0.0)
        self.cfg = dict(PRINT_DEFAULTS)
        self.cfg.update(SETTINGS["print"])
        self.devmodes = dict(self.cfg.get("devmodes") or {})
        self._loading = True
        self._prev_profile = {}

        self.setWindowTitle("Печать")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(1060, 680)
        self.resize(1180, 780)

        self.pv_timer = QTimer(self)
        self.pv_timer.setSingleShot(True)
        self.pv_timer.setInterval(250)
        self.pv_timer.timeout.connect(self.refresh_preview)

        root = QHBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(16)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(500)
        self.body = QWidget()
        form = QVBoxLayout(self.body)
        form.setContentsMargins(0, 0, 14, 0)
        form.setSpacing(6)
        scroll.setWidget(self.body)
        self.scroll = scroll

        def section(text):
            form.addSpacing(10)
            form.addWidget(label(text, "section"))

        def field(title, widget):
            form.addWidget(label(title, "muted"))
            form.addWidget(widget)

        def pair(t1, w1, t2, w2):
            row = QHBoxLayout()
            row.setSpacing(10)
            for title, widget in ((t1, w1), (t2, w2)):
                col = QVBoxLayout()
                col.setSpacing(4)
                col.addWidget(label(title, "muted"))
                col.addWidget(widget)
                row.addLayout(col, 1)
            form.addLayout(row)

        u = unit_suffix()

        section("Что печатать")
        self.what = Segmented(["Все", "Текущая", "Диапазон"])
        form.addWidget(self.what)
        self.from_field = IntField(1, 1, 9999)
        self.to_field = IntField(9999, 1, 9999)
        self.range_row = QWidget()
        range_l = QHBoxLayout(self.range_row)
        range_l.setContentsMargins(0, 0, 0, 0)
        range_l.setSpacing(10)
        for title, widget in (("С номера", self.from_field),
                              ("По номер", self.to_field)):
            col = QVBoxLayout()
            col.setSpacing(4)
            col.addWidget(label(title, "muted"))
            col.addWidget(widget)
            range_l.addLayout(col, 1)
        form.addWidget(self.range_row)
        self.order = Segmented(["Порядок 1 → n", "Порядок n → 1"])
        form.addWidget(self.order)
        self.copies = IntField(self.cfg["copies"])
        field("Копий каждой карточки", self.copies)

        section("Принтер")
        self.printer_combo = GlassCombo()
        field("Принтер", self.printer_combo)
        self.printer_info = label("", "muted")
        self.printer_info.setWordWrap(True)
        form.addWidget(self.printer_info)

        self.native_box = QWidget()
        native_l = QVBoxLayout(self.native_box)
        native_l.setContentsMargins(0, 0, 0, 0)
        native_l.setSpacing(6)
        self.media_combo = GlassCombo()
        native_l.addWidget(label("Тип бумаги (носитель)", "muted"))
        native_l.addWidget(self.media_combo)
        self.quality_combo = GlassCombo()
        native_l.addWidget(label("Качество печати (разрешение)", "muted"))
        native_l.addWidget(self.quality_combo)
        self.gray = Segmented(["Цвет", "Ч/Б"])
        native_l.addWidget(label("Цвет печати", "muted"))
        native_l.addWidget(self.gray)
        form.addWidget(self.native_box)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.driver_button = GlassButton("Настройки драйвера…")
        self.refresh_button = GlassButton("Обновить")
        self.refresh_button.setFixedWidth(120)
        row.addWidget(self.driver_button, 1)
        row.addWidget(self.refresh_button)
        form.addLayout(row)
        self.driver_check = QCheckBox(tr("Показать окно печати перед отправкой"))
        bind_i18n(self.driver_check, "Показать окно печати перед отправкой")
        form.addWidget(self.driver_check)

        section("Бумага")
        self.paper_combo = GlassCombo()
        field("Размер бумаги", self.paper_combo)
        self.custom_w = MmField(self.cfg["custom_w"])
        self.custom_h = MmField(self.cfg["custom_h"])
        self.custom_row = QWidget()
        custom_l = QHBoxLayout(self.custom_row)
        custom_l.setContentsMargins(0, 0, 0, 0)
        custom_l.setSpacing(10)
        for title, widget in ((f"Ширина, {u}", self.custom_w),
                              (f"Высота, {u}", self.custom_h)):
            col = QVBoxLayout()
            col.setSpacing(4)
            col.addWidget(label(title, "muted"))
            col.addWidget(widget)
            custom_l.addLayout(col, 1)
        form.addWidget(self.custom_row)
        self.orient = Segmented(["Книжная", "Альбомная"])
        field("Ориентация листа", self.orient)

        section("Поля")
        self.borderless = Segmented(["С полями", "Без полей"])
        form.addWidget(self.borderless)
        self.margin = MmField(self.cfg["margin"])
        self.overscan = MmField(self.cfg["overscan"])
        self.margin_box = QWidget()
        margin_l = QVBoxLayout(self.margin_box)
        margin_l.setContentsMargins(0, 0, 0, 0)
        margin_l.setSpacing(4)
        margin_l.addWidget(label(f"Свои поля, {u} (не меньше, чем у "
                                 f"принтера)", "muted"))
        margin_l.addWidget(self.margin)
        form.addWidget(self.margin_box)
        self.overscan_box = QWidget()
        over_l = QVBoxLayout(self.overscan_box)
        over_l.setContentsMargins(0, 0, 0, 0)
        over_l.setSpacing(4)
        over_l.addWidget(label(f"Заход за край листа, {u}", "muted"))
        over_l.addWidget(self.overscan)
        form.addWidget(self.overscan_box)
        self.margin_note = label("", "muted")
        self.margin_note.setWordWrap(True)
        form.addWidget(self.margin_note)

        section("Раскладка на листе")
        self.gap = MmField(self.cfg["gap"])
        self.off_x = MmField(self.cfg["off_x"], signed=True)
        self.off_y = MmField(self.cfg["off_y"], signed=True)
        field(f"Зазор между карточками, {u}", self.gap)
        pair(f"Сдвиг вправо, {u}", self.off_x,
             f"Сдвиг вниз, {u}", self.off_y)
        rotate_text = ("Поворачивать карточки, если так "
                       "помещается больше")
        self.rotate_check = QCheckBox(tr(rotate_text))
        bind_i18n(self.rotate_check, rotate_text)
        self.marks_check = QCheckBox(tr("Метки реза по краям"))
        bind_i18n(self.marks_check, "Метки реза по краям")
        form.addWidget(self.rotate_check)
        form.addWidget(self.marks_check)
        note = label("Зазор 0 — карточки стыкуются, и один рез делит две "
                     "рамки. Сдвигом выравнивают линию реза.", "muted")
        note.setWordWrap(True)
        form.addWidget(note)

        section("Цвет")
        self.color_mode = Segmented(["Принтер", "Программа"])
        field("Цветом управляет", self.color_mode)
        self.device_combo = GlassCombo()
        field("Профиль принтера и бумаги (RGB)", self.device_combo)
        self.proof_combo = GlassCombo()
        field("Имитация печати (FOGRA39…)", self.proof_combo)
        self.intent_combo = GlassCombo()
        for i, name in enumerate(INTENT_NAMES):
            self.intent_combo.addItem(name, i)
        field("Метод преобразования", self.intent_combo)
        self.bpc_check = QCheckBox(tr("Компенсация чёрной точки"))
        bind_i18n(self.bpc_check, "Компенсация чёрной точки")
        form.addWidget(self.bpc_check)
        self.color_note = label("", "muted")
        self.color_note.setWordWrap(True)
        form.addWidget(self.color_note)

        section("Пресет печати")
        self.print_preset_combo = GlassCombo()
        field("Сохранённые настройки печати", self.print_preset_combo)
        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        self.print_preset_save = GlassButton("Сохранить…")
        self.print_preset_delete = GlassButton("Удалить")
        preset_row.addWidget(self.print_preset_save)
        preset_row.addWidget(self.print_preset_delete)
        form.addLayout(preset_row)

        section("Файл")
        self.dpi_combo = GlassCombo()
        for dpi in PRINT_DPIS:
            self.dpi_combo.addItem(f"{dpi} dpi", dpi)
        field("Разрешение изображения", self.dpi_combo)
        form.addStretch(1)

        right = QVBoxLayout()
        right.setSpacing(10)
        self.preview = PrintPreview()
        right.addWidget(self.preview, 1)
        nav = QHBoxLayout()
        nav.setSpacing(8)
        self.prev_button = GlassButton("‹")
        self.prev_button.setFixedWidth(64)
        self.next_button = GlassButton("›")
        self.next_button.setFixedWidth(64)
        self.sheet_label = label("", "muted")
        self.sheet_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        nav.addWidget(self.prev_button)
        nav.addWidget(self.sheet_label, 1)
        nav.addWidget(self.next_button)
        right.addLayout(nav)
        self.status = label("", "muted")
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.close_button = GlassButton("Закрыть")
        self.print_button = GlassButton("Печать", primary=True)
        buttons.addWidget(self.close_button)
        buttons.addWidget(self.print_button)
        right.addLayout(buttons)

        root.addWidget(scroll)
        root.addLayout(right, 1)

        self.fill_printers()
        self.fill_profiles()
        self.refresh_print_presets()
        self.load_cfg()
        self._loading = False
        self.connect_all()
        self.update_state()

    def done(self, result):
        self.close_native()
        super().done(result)

    # ---------- принтеры: прямой режим Windows ----------

    def fill_printers(self):
        self.printers = list(QPrinterInfo.availablePrinters())
        self.printer_combo.blockSignals(True)
        self.printer_combo.clear()
        for info in self.printers:
            self.printer_combo.addItem(info.printerName())
        if not self.printers:
            self.printer_combo.addItem("(принтеры не найдены)")
        wanted = self.cfg["printer"] or QPrinterInfo.defaultPrinterName()
        index = self.printer_combo.findText(wanted)
        if index >= 0:
            self.printer_combo.setCurrentIndex(index)
        self.printer_combo.blockSignals(False)

    def current_printer(self):
        index = int(self.printer_combo.currentIndex())
        if 0 <= index < len(self.printers):
            return self.printers[index]
        return None

    def close_native(self):
        if self.native is not None:
            try:
                self.native.close()
            except Exception:
                pass
        self.native = None
        self.native_name = None
        self.native_base_bytes = None
        self.dm_cache = {}

    def ensure_native(self):
        """Подключает драйвер Windows напрямую; если нельзя — остаётся Qt."""
        info = self.current_printer()
        if info is None:
            self.close_native()
            return
        name = info.printerName()
        if self.native is not None and self.native_name == name:
            return
        self.close_native()
        if not native_print_available():
            return
        try:
            printer = NativePrinter(name)
            printer.open()
            self.native_caps = printer.capabilities()
            if not self.native_caps["papers"]:
                printer.close()
                return
            self.native = printer
            self.native_name = name
        except Exception:
            logger.exception("Прямая печать недоступна для %s", name)
            self.close_native()

    def native_base(self):
        if self.native_base_bytes is None:
            default = self.native.default_devmode()
            data = None
            blob = self.devmodes.get(self.native_name)
            if blob:
                try:
                    data = base64.b64decode(blob)
                except Exception:
                    data = None
            self.native_base_bytes = (data if data and len(data) == len(
                default) else default)
        return self.native_base_bytes

    def borderless_form(self, page):
        """Форма драйвера «без полей» того же размера, если она есть."""
        if page is None:
            return None
        for paper in self.native_caps["papers"]:
            if (abs(paper["w"] - page["w"]) <= self.BORDERLESS_TOLERANCE_MM
                    and abs(paper["h"] - page["h"]) <= self.BORDERLESS_TOLERANCE_MM
                    and any(w in paper["name"].lower()
                            for w in self.BORDERLESS_WORDS)):
                return paper
        return None

    def pick_native_paper(self, page, width, height):
        """Форма бумаги драйвера; в режиме «без полей» — форма без полей,
        если драйвер её предлагает."""
        short, long_ = sorted((width, height))
        if page is not None and self.eff_borderless:
            form = self.borderless_form(page)
            if form is not None:
                return form
        if page is not None:
            return page
        return {"id": 256, "name": "Custom", "w": short, "h": long_,
                "user": True}

    def native_options(self, width, height, page):
        return {"paper": self.pick_native_paper(page, width, height),
                "landscape": width > height,
                "media": self.media_combo.currentData(),
                "resolution": self.quality_combo.currentData(),
                "gray": self.gray.index == 1,
                "icm_off": self.color_mode.index == 1}

    def native_devmode(self, opts):
        key = repr(sorted(opts.items(), key=lambda kv: kv[0]))
        if key not in self.dm_cache:
            self.dm_cache[key] = self.native.make_devmode(
                self.native_base(), opts)
        return self.dm_cache[key]

    def fill_native_controls(self):
        caps = self.native_caps
        self.media_combo.blockSignals(True)
        self.media_combo.clear()
        self.media_combo.addItem("Как в драйвере", None)
        for media in caps["media"]:
            self.media_combo.addItem(media["name"], media["id"])
        self.media_combo.blockSignals(False)
        self.quality_combo.blockSignals(True)
        self.quality_combo.clear()
        self.quality_combo.addItem("Как в драйвере", None)
        for x, y in caps["resolutions"]:
            title = f"{x} dpi" if x == y else f"{x} × {y} dpi"
            self.quality_combo.addItem(title, [x, y])
        self.quality_combo.blockSignals(False)

    @staticmethod
    def select_data(combo, value):
        for i in range(int(combo.count())):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return
        combo.setCurrentIndex(0)

    def apply_hw_margins(self, metrics):
        dx, dy = metrics["dpi_x"] / 25.4, metrics["dpi_y"] / 25.4
        return (max(0.0, metrics["off_x"] / dx),
                max(0.0, metrics["off_y"] / dy),
                max(0.0, (metrics["phys_w"] - metrics["off_x"]
                          - metrics["hres"]) / dx),
                max(0.0, (metrics["phys_h"] - metrics["off_y"]
                          - metrics["vres"]) / dy))

    # ---------- принтеры: запасной путь через Qt ----------

    def ensure_printer(self):
        info = self.current_printer()
        if info is None:
            return None
        if self.printer is None or self.printer_key != info.printerName():
            self.printer = QPrinter(info, QPrinter.PrinterMode.HighResolution)
            self.printer_key = info.printerName()
            self.driver_touched = False
            self.hw_cache = {}
        return self.printer

    def apply_layout(self, printer, width, height, page):
        if page is None:
            page = QPageSize(QSizeF(min(width, height), max(width, height)),
                             QPageSize.Unit.Millimeter, "Polaroid Tool")
        printer.setPageSize(page)
        printer.setPageOrientation(QPageLayout.Orientation.Landscape
                                   if width > height
                                   else QPageLayout.Orientation.Portrait)
        printer.setFullPage(True)
        try:
            printer.setPageMargins(QMarginsF(0, 0, 0, 0),
                                   QPageLayout.Unit.Millimeter)
        except Exception:
            pass

    def hardware_margins(self, width, height, page):
        """Поля, которые принтер не может запечатать: (лево, верх, право,
        низ) в мм — из настоящих размеров контекста принтера."""
        if self.native is not None:
            try:
                opts = self.native_options(width, height, page)
                key = ("native", self.native_name, repr(opts))
                if key not in self.hw_cache:
                    metrics = self.native.metrics(self.native_devmode(opts))
                    self.hw_cache[key] = self.apply_hw_margins(metrics)
                return self.hw_cache[key]
            except Exception:
                logger.exception("Не удалось получить поля принтера")
                return (0.0, 0.0, 0.0, 0.0)
        key = (self.printer_key, round(width, 1), round(height, 1),
               self.driver_touched)
        if key in self.hw_cache:
            return self.hw_cache[key]
        margins = (0.0, 0.0, 0.0, 0.0)
        printer = self.ensure_printer()
        if printer is not None:
            try:
                self.apply_layout(printer, width, height, page)
                paper = printer.paperRect(QPrinter.Unit.Millimeter)
                area = printer.pageRect(QPrinter.Unit.Millimeter)
                margins = (
                    max(0.0, area.x() - paper.x()),
                    max(0.0, area.y() - paper.y()),
                    max(0.0, (paper.x() + paper.width())
                        - (area.x() + area.width())),
                    max(0.0, (paper.y() + paper.height())
                        - (area.y() + area.height())))
            except Exception:
                logger.exception("Не удалось получить поля принтера")
        self.hw_cache[key] = margins
        return margins

    def update_printer_info(self):
        info = self.current_printer()
        if info is None:
            self.printer_info.setText("Принтеры в системе не найдены.")
            return
        parts = []
        try:
            state = str(info.state()).split(".")[-1]
            parts.append(self.STATES.get(state, state))
        except Exception:
            pass
        if self.native is not None:
            parts.append("печать напрямую через драйвер, без окна Windows")
        try:
            res = sorted(int(r) for r in info.supportedResolutions())
            if res:
                parts.append(f"разрешения {res[0]}–{res[-1]} dpi")
        except Exception:
            pass
        text = " · ".join(parts)
        if self.native is None and self.driver_touched \
                and self.printer is not None:
            try:
                layout = self.printer.pageLayout()
                text += (f"\nДрайвер: {layout.pageSize().name()}, "
                         f"{self.printer.resolution()} dpi")
            except Exception:
                pass
        self.printer_info.setText(text)

    def open_driver_settings(self):
        if self.native is not None:
            self.open_native_properties()
            return
        printer = self.ensure_printer()
        if printer is None:
            msg_warning(self, "Печать", "Принтер не выбран.")
            return
        width, height, page = self.paper_dims()
        if width > 0 and height > 0:
            self.apply_layout(printer, width, height, page)
        dialog = QPrintDialog(printer, self)
        dialog.setWindowTitle("Настройки принтера")
        result = dialog.exec()
        if int(getattr(result, "value", result)) != 1:
            return
        self.driver_touched = True
        self.sync_from_printer(printer)
        self.hw_cache = {}
        self.update_state()

    def open_native_properties(self):
        """Скрытые настройки драйвера (без полей, режим печати): окно
        открывается только по этой кнопке и сохраняется в программе."""
        width, height, page = self.paper_dims()
        try:
            devmode = self.native_devmode(
                self.native_options(width, height, page))
            result = self.native.prompt(int(self.winId()), devmode)
        except Exception as error:
            logger.exception("Ошибка свойств драйвера")
            msg_warning(self, "Печать", f"Не удалось открыть "
                                                f"свойства драйвера: {error}")
            return
        if result is None:
            return
        self.devmodes[self.native_name] = base64.b64encode(result).decode()
        self.native_base_bytes = result
        self.dm_cache = {}
        self.hw_cache = {}
        self.sync_from_devmode(result)
        self.update_state()

    def sync_from_devmode(self, devmode):
        info = NativePrinter.read_devmode(devmode)
        self._loading = True
        for match in (lambda p: p["id"] == info["paper_id"],
                      lambda p: p["name"][:31] == info["form"]):
            found = [i for i, paper in enumerate(self.papers)
                     if paper.get("page") and match(paper["page"])]
            if found:
                self.paper_combo.setCurrentIndex(found[0])
                break
        self.orient.set_index(1 if info["landscape"] else 0, animate=False)
        self.select_data(self.media_combo, info["media"])
        self.select_data(self.quality_combo, list(info["resolution"]))
        self.gray.set_index(1 if info["gray"] else 0, animate=False)
        self._loading = False

    def sync_from_printer(self, printer):
        """Qt-путь: переносит бумагу и ориентацию драйвера в окно."""
        try:
            layout = printer.pageLayout()
            size = layout.pageSize().size(QPageSize.Unit.Millimeter)
            a, b = sorted((size.width(), size.height()))
            landscape = (layout.orientation()
                         == QPageLayout.Orientation.Landscape)
        except Exception:
            logger.exception("Не удалось прочитать настройки драйвера")
            return
        self._loading = True
        found = None
        for i, paper in enumerate(self.papers):
            if (not paper.get("custom") and abs(paper["w"] - a) <= 1.5
                    and abs(paper["h"] - b) <= 1.5):
                found = i
                break
        if found is None:
            found = len(self.papers) - 1
            self.custom_w.setValue(a)
            self.custom_h.setValue(b)
        self.paper_combo.setCurrentIndex(found)
        self.orient.set_index(1 if landscape else 0, animate=False)
        self._loading = False

    # ---------- бумага, профили ----------

    def fill_papers(self, keep=None):
        self.ensure_native()
        supported = []
        if self.native is not None:
            for paper in self.native_caps["papers"]:
                supported.append((paper["name"], paper["w"], paper["h"],
                                  paper))
            self.fill_native_controls()
        else:
            info = self.current_printer()
            if info is not None:
                try:
                    for page in info.supportedPageSizes():
                        size = page.size(QPageSize.Unit.Millimeter)
                        a, b = sorted((size.width(), size.height()))
                        supported.append((page.name(), a, b, page))
                except Exception:
                    logger.exception("Не удалось получить размеры бумаги")

        papers, used = [], set()
        for title, w, h in COMMON_PAPERS:
            match = None
            for i, (name, a, b, page) in enumerate(supported):
                if (i not in used and abs(a - min(w, h)) <= 2.5
                        and abs(b - max(w, h)) <= 2.5
                        and not any(x in name.lower()
                                    for x in self.BORDERLESS_WORDS)):
                    match = i
                    break
            if match is None:
                papers.append({"label": title, "w": min(w, h),
                               "h": max(w, h), "page": None})
            else:
                name, a, b, page = supported[match]
                used.add(match)
                papers.append({"label": f"{title}  ·  {name}", "w": a,
                               "h": b, "page": page})
        for i, (name, a, b, page) in enumerate(supported):
            if i not in used:
                papers.append({"label": name, "w": a, "h": b, "page": page})
        papers.append({"label": "Свой размер…", "custom": True})

        self.papers = papers
        self.paper_combo.blockSignals(True)
        self.paper_combo.clear()
        for paper in papers:
            self.paper_combo.addItem(paper["label"])
        wanted = keep or self.cfg["paper"]
        index = self.paper_combo.findText(wanted)
        self.paper_combo.setCurrentIndex(index if index >= 0 else 0)
        self.paper_combo.blockSignals(False)

    def fill_profiles(self):
        profiles = list_icc_profiles()
        for combo, spaces in ((self.device_combo, ("RGB",)),
                              (self.proof_combo, None)):
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("— не использовать —", "")
            for title, path, space in profiles:
                if spaces is None or space in spaces:
                    tag = f" [{space}]" if spaces is None else ""
                    combo.addItem(f"{title}{tag}", path)
            combo.addItem("Выбрать файл…", "__browse__")
            combo.blockSignals(False)
            self._prev_profile[combo] = 0

    def select_profile(self, combo, path):
        if not path:
            combo.setCurrentIndex(0)
            return
        index = combo.findData(path)
        if index < 0:
            info = profile_info(path)
            title = info[0] if info else Path(path).stem
            combo.insertItem(combo.count() - 1, title, path)
            index = combo.count() - 2
        combo.setCurrentIndex(index)
        self._prev_profile[combo] = index

    def on_profile_activated(self, combo, index):
        if combo.itemData(index) == "__browse__":
            chosen, _ = QFileDialog.getOpenFileName(
                self, "ICC-профиль", "", "ICC (*.icc *.icm)")
            if chosen and profile_info(chosen):
                self.select_profile(combo, chosen)
            else:
                if chosen:
                    msg_warning(self, "Профиль",
                                        "Файл не похож на ICC-профиль.")
                combo.setCurrentIndex(self._prev_profile.get(combo, 0))
        else:
            self._prev_profile[combo] = index
        self.on_changed()

    def set_status(self, text):
        self.status.setText(tr(text))

    def load_cfg(self):
        c = self.cfg
        self.fill_papers()
        self.what.set_index(int(c["what"]) if int(c["what"]) in (0, 1, 2)
                            else 0, animate=False)
        self.from_field.setValue(c["range_from"])
        self.to_field.setValue(c["range_to"])
        self.order.set_index(1 if c["reverse"] else 0, animate=False)
        self.orient.set_index(1 if c["landscape"] else 0, animate=False)
        self.borderless.set_index(1 if c["borderless"] else 0, animate=False)
        self.dpi_combo.setCurrentIndex(
            max(0, self.dpi_combo.findData(int(c["dpi"]))))
        self.rotate_check.setChecked(bool(c["rotate"]))
        self.marks_check.setChecked(bool(c["marks"]))
        self.color_mode.set_index(1 if c["color_mode"] == "app" else 0,
                                  animate=False)
        self.select_profile(self.device_combo, c["device"])
        self.select_profile(self.proof_combo, c["proof"])
        self.intent_combo.setCurrentIndex(
            max(0, self.intent_combo.findData(int(c["intent"]))))
        self.bpc_check.setChecked(bool(c["bpc"]))
        self.driver_check.setChecked(bool(c["driver_dialog"]))
        self.gray.set_index(1 if c["gray"] else 0, animate=False)
        self.select_data(self.media_combo, c["media"])
        self.select_data(self.quality_combo, c["quality"])

    def connect_all(self):
        self.printer_combo.activated.connect(self.on_printer)
        self.print_preset_combo.activated.connect(self.apply_print_preset)
        self.print_preset_save.clicked.connect(self.save_print_preset_dialog)
        self.print_preset_delete.clicked.connect(self.delete_print_preset)
        self.paper_combo.activated.connect(self.on_changed)
        for seg in (self.what, self.order, self.orient, self.borderless,
                    self.color_mode, self.gray):
            seg.changed.connect(self.on_changed)
        self.device_combo.activated.connect(
            lambda i: self.on_profile_activated(self.device_combo, i))
        self.proof_combo.activated.connect(
            lambda i: self.on_profile_activated(self.proof_combo, i))
        for field in (self.custom_w, self.custom_h, self.margin, self.gap,
                      self.off_x, self.off_y, self.overscan, self.copies,
                      self.from_field, self.to_field):
            field.valueEdited.connect(self.on_changed)
        for box in (self.rotate_check, self.marks_check, self.bpc_check,
                    self.driver_check):
            box.toggled.connect(self.on_changed)
        for combo in (self.dpi_combo, self.intent_combo, self.media_combo,
                      self.quality_combo):
            combo.activated.connect(self.on_changed)
        self.driver_button.clicked.connect(self.open_driver_settings)
        self.refresh_button.clicked.connect(self.on_refresh)
        self.prev_button.clicked.connect(lambda: self.go_sheet(-1))
        self.next_button.clicked.connect(lambda: self.go_sheet(1))
        self.close_button.clicked.connect(self.reject)
        self.print_button.clicked.connect(self.do_print)

    def refresh_print_presets(self, select=None):
        names = sorted(k for k, v in SETTINGS.get("print_presets", {}).items()
                       if isinstance(k, str) and isinstance(v, dict))
        self.print_preset_combo.blockSignals(True)
        self.print_preset_combo.clear()
        self.print_preset_combo.addItem("— не выбран —")
        for name in names:
            self.print_preset_combo.addItem(name)
        if select in names:
            self.print_preset_combo.setCurrentIndex(names.index(select) + 1)
        else:
            self.print_preset_combo.setCurrentIndex(0)
        self.print_preset_combo.blockSignals(False)

    def apply_print_preset(self, index):
        names = sorted(k for k, v in SETTINGS.get("print_presets", {}).items()
                       if isinstance(k, str) and isinstance(v, dict))
        index = int(index)
        if index <= 0 or index > len(names):
            return
        preset = SETTINGS["print_presets"].get(names[index - 1])
        if not isinstance(preset, dict):
            return
        self._loading = True
        try:
            self.cfg = dict(PRINT_DEFAULTS)
            self.cfg.update(preset)
            self.devmodes = dict(self.cfg.get("devmodes") or {})
            self.load_cfg()
        finally:
            self._loading = False
        self.update_state()
        self.set_status(f"Применён пресет печати: {names[index - 1]}")

    def save_print_preset_dialog(self):
        default_name = (self.printer_combo.currentText() + " · " +
                        self.current_paper().get("label", ""))
        name, ok = dlg_get_text(
            self, "Сохранить пресет печати", "Название пресета:",
            text=default_name[:80])
        if not ok or not name.strip():
            return
        name = name.strip()
        presets = dict(SETTINGS.get("print_presets", {}))
        presets[name] = self.collect_cfg()
        SETTINGS["print_presets"] = presets
        save_settings()
        self.refresh_print_presets(select=name)
        self.set_status(f"Пресет печати сохранён: {name}")

    def delete_print_preset(self):
        index = int(self.print_preset_combo.currentIndex())
        names = sorted(k for k, v in SETTINGS.get("print_presets", {}).items()
                       if isinstance(k, str) and isinstance(v, dict))
        if index <= 0 or index > len(names):
            return
        name = names[index - 1]
        answer = msg_question(
            self, "Удалить пресет печати", f"Удалить пресет «{name}»?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        presets = dict(SETTINGS.get("print_presets", {}))
        presets.pop(name, None)
        SETTINGS["print_presets"] = presets
        save_settings()
        self.refresh_print_presets()

    # ---------- состояние ----------

    def on_refresh(self):
        self._loading = True
        self.cfg["printer"] = self.printer_combo.currentText()
        self.close_native()
        self.fill_printers()
        self.fill_papers(self.paper_combo.currentText())
        self._loading = False
        self.printer = None
        self.hw_cache = {}
        self.on_changed()

    def on_printer(self, *_):
        self.printer = None
        self.hw_cache = {}
        self.close_native()
        self.fill_papers(self.paper_combo.currentText())
        self.on_changed()

    def on_changed(self, *_):
        if not self._loading:
            self.sheet_index = 0
            self.update_state()

    def current_paper(self):
        index = int(self.paper_combo.currentIndex())
        return self.papers[max(0, min(len(self.papers) - 1, index))]

    def paper_dims(self):
        """(ширина, высота, страница драйвера или None) с ориентацией."""
        paper = self.current_paper()
        if paper.get("custom"):
            w = self.custom_w.value() or 0.0
            h = self.custom_h.value() or 0.0
            w, h = min(w, h), max(w, h)
            page = None
        else:
            w, h, page = paper["w"], paper["h"], paper["page"]
        if self.orient.index == 1:
            w, h = h, w
        return w, h, page

    def collect_cfg(self):
        paper = self.current_paper()
        return {
            "printer": self.printer_combo.currentText(),
            "paper": paper["label"],
            "landscape": self.orient.index == 1,
            "custom_w": self.custom_w.value() or 100.0,
            "custom_h": self.custom_h.value() or 150.0,
            "copies": self.copies.value(),
            "margin": self.margin.value() or 0.0,
            "gap": self.gap.value() or 0.0,
            "off_x": self.off_x.value() or 0.0,
            "off_y": self.off_y.value() or 0.0,
            "rotate": self.rotate_check.isChecked(),
            "marks": self.marks_check.isChecked(),
            "dpi": self.dpi_combo.currentData() or 600,
            "color_mode": "app" if self.color_mode.index == 1 else "printer",
            "device": self.device_combo.currentData() or "",
            "proof": self.proof_combo.currentData() or "",
            "intent": self.intent_combo.currentData() or 0,
            "bpc": self.bpc_check.isChecked(),
            "driver_dialog": self.driver_check.isChecked(),
            "borderless": self.borderless.index == 1,
            "overscan": self.overscan.value() or 0.0,
            "reverse": self.order.index == 1,
            "what": self.what.index,
            "range_from": self.from_field.value(),
            "range_to": self.to_field.value(),
            "media": self.media_combo.currentData(),
            "quality": self.quality_combo.currentData(),
            "gray": self.gray.index == 1,
            "devmodes": dict(self.devmodes),
        }

    def selected_jobs(self, cfg):
        """Задачи по выбору «что печатать» и порядку 1 → n / n → 1."""
        if cfg["what"] == 1:
            jobs = self.collect_jobs(True)
        else:
            jobs = self.collect_jobs(False)
            if cfg["what"] == 2:
                start = max(1, cfg["range_from"])
                end = max(start, cfg["range_to"])
                jobs = jobs[start - 1:end]
        if cfg["reverse"]:
            jobs = jobs[::-1]
        return jobs

    def try_layout(self, entries, cfg, sheet_w, sheet_h, page, borderless):
        """Раскладка для режима с полями или без. Если карточка входит
        на лист, но не входит в печатаемую область, это можно решить
        режимом без полей, поэтому ошибка не тупиковая."""
        self.eff_borderless = borderless
        hw = self.hardware_margins(sheet_w, sheet_h, page)
        self._last_hw = hw
        margins = ((0.0, 0.0, 0.0, 0.0) if borderless
                   else tuple(max(cfg["margin"], v) for v in hw))
        specs = make_sheet_specs(entries, sheet_w, sheet_h, cfg["gap"],
                                 margins, cfg["off_x"], cfg["off_y"],
                                 cfg["rotate"])
        return hw, specs

    def update_state(self):
        cfg = self.collect_cfg()
        direct = self.native is not None
        self.native_box.setVisible(direct)
        self.driver_check.setVisible(not direct)
        self.driver_button.setText("Скрытые настройки драйвера…" if direct
                                   else "Настройки драйвера…")
        self.custom_row.setVisible(bool(self.current_paper().get("custom")))
        self.range_row.setVisible(cfg["what"] == 2)
        app_color = cfg["color_mode"] == "app"
        for widget in (self.device_combo, self.proof_combo, self.intent_combo,
                       self.bpc_check):
            widget.setEnabled(app_color)
        if app_color:
            self.color_note.setText(
                "Цвет считает программа (sRGB → профиль), а ICM драйвера "
                "выключается. Если у драйвера есть своя коррекция "
                "(у Epson — «Без цветокоррекции», No Color Adjustment), "
                "отключите и её в скрытых настройках, иначе цвет поправится "
                "дважды.")
        else:
            self.color_note.setText(
                "Файл уйдёт в sRGB без изменений, цвет настроит драйвер.")
        self.update_printer_info()

        sheet_w, sheet_h, page = self.paper_dims()
        jobs = self.selected_jobs(cfg)
        self.specs = []
        self.eff_borderless = bool(cfg["borderless"])
        self.margin_box.setVisible(not self.eff_borderless)
        self.overscan_box.setVisible(self.eff_borderless)
        if not jobs or sheet_w <= 0 or sheet_h <= 0:
            self.preview.set_state(None, None, False, False,
                                   "Нет карточек для печати")
            self.sheet_label.setText("")
            self.set_status("Нет карточек для печати")
            return
        if sheet_w * sheet_h > MAX_SHEET_AREA_MM2:
            text = (f"Слишком большой лист: {fmt_mm(sheet_w)} × "
                    f"{fmt_mm(sheet_h)} {unit_suffix()}. Уменьшите размер "
                    f"бумаги, чтобы не переполнить память.")
            self.preview.set_state(None, None, False, False, text)
            self.sheet_label.setText("")
            self.set_status(text)
            return
        entries = [job for job in jobs for _ in range(cfg["copies"])]

        auto = False
        plain_hw = (0.0, 0.0, 0.0, 0.0)
        try:
            hw, specs = self.try_layout(entries, cfg, sheet_w, sheet_h, page,
                                        cfg["borderless"])
            if not cfg["borderless"]:
                plain_hw = hw
        except ValueError as error:
            if cfg["borderless"]:
                self.show_layout_error(str(error), sheet_w, sheet_h,
                                       self._last_hw, False)
                return
            plain_hw = self._last_hw
            try:
                hw, specs = self.try_layout(entries, cfg, sheet_w, sheet_h,
                                            page, True)
                auto = True
            except ValueError as error2:
                self.eff_borderless = False
                self.show_layout_error(str(error2), sheet_w, sheet_h,
                                       plain_hw, True)
                return
        self.specs = specs
        eff = self.eff_borderless
        self.margin_box.setVisible(not eff)
        self.overscan_box.setVisible(eff)

        if eff:
            form = (self.borderless_form(page) if direct else None)
            if form is not None:
                text = f"Без полей: форма «{form['name']}»."
            else:
                text = ("Печать без полей: в драйвере нет отдельной формы "
                        "для этого размера, поэтому включите «Без полей» в "
                        "скрытых настройках драйвера.")
                plan = specs[0]["plan"]
                clip = max(0.0, plain_hw[0] - plan["x0"],
                           plain_hw[1] - plan["y0"],
                           plan["x0"] + plan["grid_w"]
                           - (sheet_w - plain_hw[2]),
                           plan["y0"] + plan["grid_h"]
                           - (sheet_h - plain_hw[3]))
                if clip > 0.05:
                    text += (f" Без этого драйвер может обрезать края "
                             f"карточки примерно на {clip:.1f} мм.")
            if auto:
                text = (f"Карточка входит на лист, но не входит в "
                        f"печатаемую область с полями "
                        f"({sheet_w - plain_hw[0] - plain_hw[2]:.1f} × "
                        f"{sheet_h - plain_hw[1] - plain_hw[3]:.1f} мм), "
                        f"поэтому печать идёт без полей. " + text)
            self.margin_note.setText(
                text + " Заход за край закрывает белую кромку при неточной "
                "подаче.")
        else:
            self.margin_note.setText(
                "Минимальные поля принтера для этой бумаги: "
                f"слева {hw[0]:.1f}, сверху {hw[1]:.1f}, справа {hw[2]:.1f}, "
                f"снизу {hw[3]:.1f} мм. Красный пунктир на схеме — "
                "печатаемая область.")

        self.sheet_index = max(0, min(self.sheet_index, len(self.specs) - 1))
        sizes = {(round(j["style"].w, 2), round(j["style"].h, 2))
                 for j in jobs}
        self.set_status(
            f"Карточек: {len(entries)}  ·  листов: {len(self.specs)}"
            + ("  ·  без полей (подобрано автоматически)" if auto else "")
            + ("  ·  кадры разных размеров идут на разных листах"
               if len(sizes) > 1 else ""))
        self.show_sheet(cfg)

    def show_layout_error(self, text, sheet_w, sheet_h, hw, tried_borderless):
        area_w = sheet_w - hw[0] - hw[2]
        area_h = sheet_h - hw[1] - hw[3]
        text += (f" Лист {sheet_w:.1f} × {sheet_h:.1f} мм"
                 + ("" if tried_borderless else
                    f", печатаемая область {area_w:.1f} × {area_h:.1f} мм")
                 + ".")
        self.preview.set_state(None, None, False, False, text)
        self.sheet_label.setText("")
        self.set_status(text)

    def go_sheet(self, delta):
        if not self.specs:
            return
        self.sheet_index = max(0, min(len(self.specs) - 1,
                                      self.sheet_index + delta))
        self.show_sheet(self.collect_cfg())

    def show_sheet(self, cfg):
        spec = self.specs[self.sheet_index]
        plan = spec["plan"]
        self.sheet_label.setText(
            f"Лист {self.sheet_index + 1} из {len(self.specs)}  ·  "
            f"{len(spec['jobs'])} на листе, сетка {plan['cols']} × "
            f"{plan['rows']}")
        self.prev_button.setEnabled(self.sheet_index > 0)
        self.next_button.setEnabled(self.sheet_index < len(self.specs) - 1)
        self.preview.set_state(plan, None, cfg["marks"], self.eff_borderless,
                               "Загрузка предпросмотра…")
        self.pv_timer.start()

    def job_key(self, job):
        style = job["style"]
        return repr((str(job["path"]), style.name, round(style.w, 2),
                     round(style.h, 2), job["settings"], job["caption"],
                     tuple(job["layout"]), job["rot"], job.get("effect"),
                     round(BLEED_MM, 2)))

    def refresh_preview(self):
        """Настоящее изображение листа в малом разрешении."""
        if not self.specs:
            return
        cfg = self.collect_cfg()
        spec = self.specs[min(self.sheet_index, len(self.specs) - 1)]
        try:
            cards = []
            for job in spec["jobs"]:
                key = self.job_key(job)
                if key not in self.thumb_cache:
                    if len(self.thumb_cache) > 40:
                        self.thumb_cache.clear()
                    self.thumb_cache[key] = render_card_image(
                        dict(job, ppmm=PREVIEW_PX_PER_MM), self.font_path)
                bleed = BLEED_MM if job["style"].borderless else 0.0
                cards.append((self.thumb_cache[key], bleed))
            dpi = PREVIEW_PX_PER_MM * 25.4
            sheet = compose_sheet(cards, spec["plan"], dpi, False, dpi)
            self.preview.set_state(spec["plan"], pil_to_qimage(sheet),
                                   cfg["marks"], self.eff_borderless,
                                   f"{fmt_mm(spec['plan']['sheet'][0])} × "
                                   f"{fmt_mm(spec['plan']['sheet'][1])} "
                                   f"{unit_suffix()}")
        except Exception:
            logger.exception("Ошибка предпросмотра печати")
            self.preview.set_state(spec["plan"], None, cfg["marks"],
                                   self.eff_borderless,
                                   "Предпросмотр недоступен, см. лог")

    # ---------- печать ----------

    def render_sheet_cards(self, pool, jobs):
        """Рисует нужные карточки листа параллельно, окно остаётся живым."""
        unique = []
        for job in jobs:
            if not any(job is other for other in unique):
                unique.append(job)
        futures = {id(job): pool.submit(
            render_card_image, dict(job, to_srgb=True), self.font_path)
            for job in unique}
        while not all(f.done() for f in futures.values()):
            QApplication.processEvents()
            time.sleep(0.03)
        return {key: future.result() for key, future in futures.items()}

    def iter_sheets(self, pool, specs, cfg, dpi):
        """Готовые листы по одному: карточки, раскладка, цвет."""
        for index, spec in enumerate(specs):
            self.set_status(f"Печать: лист {index + 1} из {len(specs)}…")
            QApplication.processEvents()
            cards = self.render_sheet_cards(pool, spec["jobs"])
            pairs = [(cards[id(job)],
                      BLEED_MM if job["style"].borderless else 0.0)
                     for job in spec["jobs"]]
            sheet = compose_sheet(pairs, spec["plan"], dpi, cfg["marks"])
            if cfg["color_mode"] == "app":
                sheet = color_manage(sheet, cfg["device"], cfg["proof"],
                                     cfg["intent"], cfg["bpc"])
            yield sheet

    def do_print(self):
        cfg = self.collect_cfg()
        SETTINGS["print"] = cfg
        save_settings()

        info = self.current_printer()
        if info is None:
            msg_warning(self, "Печать", "Принтер не выбран.")
            return
        if not self.specs:
            msg_information(self, "Печать",
                                    "Нет карточек для печати.")
            return
        width, height, page = self.paper_dims()
        printer = None
        if self.native is None:
            printer = self.ensure_printer()
            if printer is None:
                msg_warning(self, "Печать", "Принтер не выбран.")
                return
            self.apply_layout(printer, width, height, page)
            if cfg["driver_dialog"]:
                dialog = QPrintDialog(printer, self)
                dialog.setWindowTitle("Печать: настройки принтера")
                result = dialog.exec()
                if int(getattr(result, "value", result)) != 1:
                    return
                self.driver_touched = True
                self.sync_from_printer(printer)
                self.hw_cache = {}
                self.update_state()
                cfg = self.collect_cfg()
                width, height, page = self.paper_dims()
                if not self.specs:
                    return
            printer.setFullPage(True)
        cfg["borderless"] = self.eff_borderless

        dpi = int(cfg["dpi"])
        limit = int(math.sqrt(MAX_SHEET_PIXELS / (width * height)) * 25.4)
        if limit < 150:
            msg_warning(
                self, "Печать",
                f"Лист {fmt_mm(width)} × {fmt_mm(height)} {unit_suffix()} "
                f"слишком большой для печати. Уменьшите размер бумаги.")
            return
        dpi = max(150, min(dpi, limit))
        specs = list(self.specs)

        self.scroll.setEnabled(False)
        self.print_button.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        printed = 0
        try:
            if self.native is not None:
                printed = self.print_native(specs, cfg, dpi, width, height,
                                            page)
            else:
                printed = self.print_qt(printer, specs, cfg, dpi)
        except Exception as error:
            logger.exception("Ошибка печати")
            QApplication.restoreOverrideCursor()
            msg_critical(self, "Печать", f"Ошибка печати: {error}")
        else:
            QApplication.restoreOverrideCursor()
        self.scroll.setEnabled(True)
        self.print_button.setEnabled(True)
        if printed:
            self.set_status(f"Отправлено на печать: {printed} л.")
            logger.info("Печать: %s листов, %s, %s dpi, поля: %s, цвет: %s, "
                        "режим: %s", printed, info.printerName(), dpi,
                        "без" if cfg["borderless"] else "с",
                        cfg["color_mode"],
                        "напрямую" if self.native is not None else "Qt")
        else:
            self.update_state()

    def print_native(self, specs, cfg, dpi, width, height, page):
        opts = self.native_options(width, height, page)
        devmode = self.native_devmode(opts)
        workers = max(2, min(6, os.cpu_count() or 2))
        overscan = cfg["overscan"] if cfg["borderless"] else 0.0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return self.native.print_job(
                devmode, "Polaroid Tool",
                self.iter_sheets(pool, specs, cfg, dpi), overscan)

    def print_qt(self, printer, specs, cfg, dpi):
        painter = QPainter()
        if not painter.begin(printer):
            raise RuntimeError("Не удалось начать печать на этом принтере.")
        printed = 0
        workers = max(2, min(6, os.cpu_count() or 2))
        try:
            paper_px = printer.paperRect(QPrinter.Unit.DevicePixel)
            paper_mm = printer.paperRect(QPrinter.Unit.Millimeter)
            px_mm = (paper_px.width() / paper_mm.width()
                     if paper_mm.width() else 1.0)
            over = (cfg["overscan"] * px_mm) if cfg["borderless"] else 0.0
            target = QRectF(-over, -over, paper_px.width() + 2 * over,
                            paper_px.height() + 2 * over)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for index, sheet in enumerate(
                        self.iter_sheets(pool, specs, cfg, dpi)):
                    if (paper_px.width() > paper_px.height()) != (
                            sheet.width > sheet.height):
                        sheet = sheet.rotate(90, expand=True)
                    if index:
                        printer.newPage()
                    painter.drawImage(target, pil_to_qimage(sheet))
                    printed += 1
        finally:
            painter.end()
        return printed


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Polaroid Tool")
        self.setWindowIcon(app_icon())
        self.setAcceptDrops(True)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1320, screen.width() - 40),
                    min(920, screen.height() - 60))
        self.setMinimumSize(min(1120, screen.width() - 40),
                            min(880, screen.height() - 60))

        self.items = {}
        self.order = []
        self.cur = None
        self.style_obj = STYLES[0]
        self.fonts = {}
        self.font_path = None
        self.loading = False
        self.exporting = False
        self.cancel_event = threading.Event()
        self.intro_pending = True
        self.orient_mode = None   # None = авто, иначе "portrait"/"landscape"
        self.custom_style = None
        self.custom_active = False
        self.custom_open = False
        self.custom_fields = {}
        self._custom_target = 0
        self.saved_styles = load_saved_styles()
        self.editing_saved = None
        self.custom_titles = {}
        self.project_path = None
        self.pending_state = {}
        self.pending_current = None
        self.project_missing = 0
        self._theming = False
        self.effect_id = None          # по умолчанию эффекты выключены
        self._fx_source = None         # (ключ, PIL-картинка) для текущего фото
        self.bus = Bus()
        self._close_when_idle = False
        self._loading_failed = 0
        self._undo_stack = []
        self._redo_stack = []
        self._undo_restoring = False
        self._undo_key = None
        self._undo_time = 0.0
        self._undo_limit = 40
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(1200)
        self._autosave_timer.timeout.connect(self._autosave_now)
        self._favorites_only = False
        self._add_menu = None
        self.watermark_text = ""
        self.watermark_position = "br"
        self.watermark_opacity = WATERMARK_OPACITY_DEFAULT

        self.build()
        self.connect_signals()
        self._restore_window_geometry()
        if os.environ.get("POLAROID_NO_RECOVERY") != "1":
            QTimer.singleShot(650, self._offer_autosave)
            QTimer.singleShot(1100, self._offer_onboarding)

        threading.Thread(target=self.font_worker, daemon=True,
                         name="fonts").start()

        self.setWindowOpacity(0.0)
        self._fade = FrameTween(self)
        self._fade.setDuration(420)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.valueChanged.connect(
            lambda v: self.setWindowOpacity(float(v)))
        self._fade.finished.connect(lambda: self.setWindowOpacity(1.0))
        self._fade.start()
        # Страховка: даже при сбое кадрового клока окно не должно остаться
        # прозрачным и недоступным для пользователя.
        QTimer.singleShot(850, lambda: self.setWindowOpacity(1.0))

        try:
            QApplication.styleHints().colorSchemeChanged.connect(
                self.on_system_scheme_changed)
        except Exception:
            pass

        logger.info("Программа запущена")

    def _restore_window_geometry(self):
        raw = SETTINGS.get("window_geometry")
        if not isinstance(raw, str) or not raw:
            return
        try:
            self.restoreGeometry(QByteArray.fromBase64(raw.encode("ascii")))
        except Exception:
            logger.exception("Не удалось восстановить размер окна")

    def _save_window_geometry(self):
        try:
            SETTINGS["window_geometry"] = bytes(
                self.saveGeometry().toBase64()).decode("ascii")
        except Exception:
            logger.exception("Не удалось сохранить размер окна")

    # ---------- отмена и повтор действий ----------

    def _undo_snapshot(self):
        items = {}
        for path in self.order:
            item = self.items.get(path)
            if item is None or item.src is None:
                continue
            items[path] = {
                "h": item.h, "v": item.v, "zoom": item.zoom,
                "caption": item.caption, "layout": list(item.layout),
                "orientation": item.orientation, "rot": item.rot,
                "adjust": dict(item.adjust),
            }
        fx_params = {eid: dict(values) for eid, values
                     in SETTINGS["fx_params"].items()
                     if isinstance(values, dict)}
        return {
            "items": items,
            "current": self.cur.path if self.cur is not None else None,
            "effect": self.effect_id,
            "fx_params": fx_params,
            "watermark": self.watermark_text,
            "watermark_position": self.watermark_position,
            "watermark_opacity": self.watermark_opacity,
        }

    def _remember_undo(self, key=None):
        """Сохраняет снимок состояния ПЕРЕД изменением.

        key объединяет быстрые изменения одного жеста (набор текста,
        перетаскивание ползунка) в один шаг отмены.
        """
        if self._undo_restoring:
            return
        now = time.monotonic()
        if (key is not None and self._undo_key == key
                and now - self._undo_time < 0.9):
            self._undo_time = now
            return
        snapshot = self._undo_snapshot()
        if not self._undo_stack or self._undo_stack[-1] != snapshot:
            self._undo_stack.append(snapshot)
            if len(self._undo_stack) > self._undo_limit:
                del self._undo_stack[0]
            self._redo_stack.clear()
        self._undo_key = key
        self._undo_time = now
        self._update_undo_actions()
        self._schedule_autosave()

    def _clear_undo_history(self):
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._undo_key = None
        self._undo_time = 0.0
        self._update_undo_actions()

    def _update_undo_actions(self):
        if hasattr(self, "undo_action"):
            self.undo_action.setEnabled(bool(self._undo_stack))
            self.redo_action.setEnabled(bool(self._redo_stack))

    def _restore_undo_snapshot(self, snapshot):
        self._undo_restoring = True
        try:
            SETTINGS["fx_params"] = {
                eid: dict(values) for eid, values
                in snapshot.get("fx_params", {}).items()}
            self.watermark_text = str(snapshot.get("watermark", ""))
            self.preview.watermark_text = self.watermark_text
            self.watermark_position = normalize_watermark_position(
                snapshot.get("watermark_position"))
            self.watermark_opacity = normalize_watermark_opacity(
                snapshot.get("watermark_opacity"))
            self.preview.watermark_position = self.watermark_position
            self.preview.watermark_opacity = self.watermark_opacity
            for path, state in snapshot["items"].items():
                item = self.items.get(path)
                if item is None or item.src is None:
                    continue
                turns = (int(state["rot"]) - item.rot) % 4
                if turns:
                    item.src = rotate_qimage(item.src, turns)
                    if item.back is not None:
                        item.back = rotate_qimage(item.back, turns)
                    row = self.order.index(path)
                    entry = self.list.item(row)
                    if entry is not None:
                        entry.setIcon(QIcon(rounded_pixmap(
                            center_square(item.src), THUMB_PX, 22)))
                item.h = int(state["h"])
                item.v = int(state["v"])
                item.zoom = int(state["zoom"])
                item.caption = str(state["caption"])
                item.layout = list(state["layout"])
                item.orientation = state["orientation"]
                item.rot = int(state["rot"])
                item.adjust = normalize_adjust(state.get("adjust"))

            target_path = snapshot.get("current")
            target = self.items.get(target_path) if target_path is not None else None
            if target is None or target.src is None:
                target = next((self.items[path] for path in self.order
                               if self.items.get(path) is not None
                               and self.items[path].src is not None), None)
            if target is not None:
                row = self.order.index(target.path)
                self.list.blockSignals(True)
                self.list.setCurrentRow(row)
                self.list.blockSignals(False)
                self.select(target)
            effect = snapshot.get("effect")
            self.on_effect_selected(effect if effect in EFFECTS else None)
            if self.fx_stack.currentWidget() is self.effect_editor:
                if self.effect_id in EFFECTS:
                    self.effect_editor.open(
                        self.effect_id, effect_params(self.effect_id),
                        effect_default_params(self.effect_id))
                else:
                    self.fx_stack.setCurrentWidget(self.effects_strip)
            self.refresh_effect_thumbs()
        finally:
            self._undo_restoring = False
            self._undo_key = None
            self._undo_time = 0.0

    def undo(self):
        if self.loading or self.exporting or not self._undo_stack:
            return
        current = self._undo_snapshot()
        target = self._undo_stack.pop()
        self._redo_stack.append(current)
        self._restore_undo_snapshot(target)
        self._update_undo_actions()

    def redo(self):
        if self.loading or self.exporting or not self._redo_stack:
            return
        current = self._undo_snapshot()
        target = self._redo_stack.pop()
        self._undo_stack.append(current)
        self._restore_undo_snapshot(target)
        self._update_undo_actions()

    def _select_effect_with_undo(self, eid):
        if not self._undo_restoring and eid != self.effect_id:
            self._remember_undo()
        self.on_effect_selected(eid)

    def closeEvent(self, event):
        if self.exporting:
            if self._close_when_idle:
                event.ignore()
                return
            answer = msg_question(
                self, "Экспорт PDF",
                "Идёт экспорт PDF. Отменить его и закрыть программу?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._close_when_idle = True
            self.cancel_event.set()
            self.set_status("Отмена экспорта перед закрытием…")
            event.ignore()
            return
        if os.environ.get("POLAROID_NO_RECOVERY") != "1":
            self._autosave_now()
        self._save_window_geometry()
        save_settings()
        super().closeEvent(event)

    # ---------- построение ----------

    def build(self):
        self.backdrop = Backdrop()
        self.setCentralWidget(self.backdrop)

        root = QVBoxLayout(self.backdrop)
        root.setContentsMargins(SHADOW, SHADOW, SHADOW, 10)
        root.setSpacing(0)

        row = QHBoxLayout()
        row.setSpacing(0)
        root.addLayout(row, 1)

        # --- левая панель
        left, left_l = make_panel()
        self.left_panel = left
        left.setFixedWidth(356)
        left_l.addWidget(label("Фотографии", "title"))
        left_l.addSpacing(4)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.add_button = GlassButton("Добавить папку")
        self.clear_button = GlassButton("Очистить")
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.clear_button)
        left_l.addLayout(buttons)
        left_l.addSpacing(4)

        self.list = PhotoList()
        self.list.setIconSize(QSize(56, 56))
        self.list.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setSpacing(2)
        self.list.viewport().setAutoFillBackground(False)
        left_l.addWidget(self.list, 1)
        row.addWidget(left)

        # --- правая колонка
        right = QVBoxLayout()
        right.setSpacing(0)
        row.addLayout(right, 1)

        style_panel, style_l = make_panel(QHBoxLayout)
        style_l.setSpacing(12)
        self.style_combo = GlassCombo()
        self.style_combo.addItems(self.style_labels())
        self.orient = Segmented(["Вертикально", "Горизонтально"])
        style_l.addWidget(self.style_combo, 1)
        self.orient_all_button = GlassButton("Ко всем")
        self.orient_all_button.setFixedWidth(112)
        self.orient_auto_button = GlassButton("Авто")
        self.orient_auto_button.setFixedWidth(92)
        style_l.addWidget(self.orient)
        style_l.addWidget(self.orient_all_button)
        style_l.addWidget(self.orient_auto_button)
        self.custom_toggle = ChevronButton()
        self.custom_toggle.hide()          # только для своих размеров
        style_l.addWidget(self.custom_toggle)
        right.addWidget(style_panel)

        self.custom_wrap = QWidget()
        wrap_l = QVBoxLayout(self.custom_wrap)
        wrap_l.setContentsMargins(0, 0, 0, 0)
        self.custom_panel, custom_l = make_panel()
        custom_l.setSpacing(12)

        cells = QHBoxLayout()
        cells.setSpacing(12)
        for key, title, default in (
                ("w", "Ширина", 88), ("h", "Высота", 107),
                ("left", "Поле слева", 4.5), ("right", "Поле справа", 4.5),
                ("top", "Поле сверху", 4.5), ("bottom", "Поле снизу", 23.5)):
            cell = QVBoxLayout()
            cell.setSpacing(4)
            caption = label(f"{title}, {unit_suffix()}", "muted")
            self.custom_titles[key] = (caption, title)
            cell.addWidget(caption)
            field = MmField(default)
            field.valueEdited.connect(self.on_custom_changed)
            self.custom_fields[key] = field
            cell.addWidget(field)
            cells.addLayout(cell, 1)
        custom_l.addLayout(cells)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(tr("Название стиля, чтобы сохранить"))
        self.name_edit.setFixedHeight(40)
        self.save_style_button = GlassButton("Сохранить")
        self.save_style_button.setFixedWidth(130)
        self.delete_style_button = GlassButton("Удалить")
        self.delete_style_button.setFixedWidth(110)
        self.delete_style_button.hide()
        name_row.addWidget(self.name_edit, 1)
        name_row.addWidget(self.save_style_button)
        name_row.addWidget(self.delete_style_button)
        custom_l.addLayout(name_row)

        wrap_l.addWidget(self.custom_panel)
        self.custom_wrap.setMaximumHeight(0)
        self.custom_wrap.hide()
        right.addWidget(self.custom_wrap)

        self.custom_anim = FrameTween(self)
        self.custom_anim.setDuration(420)
        self.custom_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.custom_anim.valueChanged.connect(
            lambda v: self.custom_wrap.setMaximumHeight(int(v)))
        self.custom_anim.finished.connect(self.on_custom_anim_finished)

        preview_panel, preview_l = make_panel()
        preview_l.setContentsMargins(SHADOW + 8, SHADOW + 8,
                                     SHADOW + 8, SHADOW + 8)
        self.preview = Preview()
        preview_l.addWidget(self.preview)
        right.addWidget(preview_panel, 1)

        controls, controls_l = make_panel(QHBoxLayout)
        self.controls_panel = controls
        controls_l.setSpacing(PAD)

        crop_col = QGridLayout()
        crop_col.setHorizontalSpacing(12)
        crop_col.setVerticalSpacing(8)
        crop_col.setColumnStretch(1, 1)
        crop_title = label("Кадр", "section")
        crop_hint = label("Фото можно двигать мышью", "muted")
        crop_col.addWidget(crop_title, 0, 0)
        crop_col.addWidget(crop_hint, 0, 1, 1, 2, Qt.AlignmentFlag.AlignRight)
        self.crop_labels = [crop_title, crop_hint]

        self.h_slider = GlassSlider(-100, 100, 0)
        self.v_slider = GlassSlider(-100, 100, 0)
        self.z_slider = GlassSlider(100, 180, 100)
        self.h_value, self.v_value, self.z_value = (
            label("0", "value"), label("0", "value"), label("100%", "value"))
        self.crop_labels.extend((self.h_value, self.v_value, self.z_value))

        for r, (text, slider, value) in enumerate((
                ("По горизонтали", self.h_slider, self.h_value),
                ("По вертикали", self.v_slider, self.v_value),
                ("Масштаб", self.z_slider, self.z_value)), start=1):
            name_label = label(text)
            crop_col.addWidget(name_label, r, 0)
            self.crop_labels.append(name_label)
            crop_col.addWidget(slider, r, 1)
            value.setFixedWidth(48)
            value.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
            crop_col.addWidget(value, r, 2)

        crop_buttons = QHBoxLayout()
        crop_buttons.setSpacing(8)
        self.reset_button = GlassButton("Сбросить")
        self.center_button = GlassButton("Центрировать")
        crop_buttons.addWidget(self.reset_button)
        crop_buttons.addWidget(self.center_button)
        crop_col.addLayout(crop_buttons, 4, 0, 1, 3)
        crop_col.setRowMinimumHeight(4, 52)

        caption_col = QGridLayout()
        caption_col.setHorizontalSpacing(12)
        caption_col.setVerticalSpacing(8)
        caption_col.setColumnStretch(1, 1)
        caption_title = label("Подпись", "section")
        caption_hint = label("Подпись можно двигать мышью", "muted")
        caption_col.addWidget(caption_title, 0, 0)
        caption_col.addWidget(caption_hint, 0, 1, 1, 2,
                              Qt.AlignmentFlag.AlignRight)
        self.caption_labels = [caption_title, caption_hint]

        self.caption_edit = QLineEdit()
        self.caption_edit.setFixedHeight(40)
        self.font_combo = GlassCombo()
        self.size_slider = GlassSlider(20, 120,
                                       round(DEFAULT_LAYOUT[2] * 1000))
        self.size_value = label("60", "value")
        self.size_value.setFixedWidth(48)
        self.size_value.setAlignment(Qt.AlignmentFlag.AlignRight
                                     | Qt.AlignmentFlag.AlignVCenter)
        self.caption_labels.append(self.size_value)

        caption_text_label = label("Текст")
        caption_col.addWidget(caption_text_label, 1, 0)
        caption_col.addWidget(self.caption_edit, 1, 1, 1, 2)
        caption_font_label = label("Шрифт")
        caption_col.addWidget(caption_font_label, 2, 0)
        caption_col.addWidget(self.font_combo, 2, 1, 1, 2)
        caption_size_label = label("Размер")
        caption_col.addWidget(caption_size_label, 3, 0)
        self.caption_labels.extend(
            (caption_text_label, caption_font_label, caption_size_label))
        caption_col.addWidget(self.size_slider, 3, 1)
        caption_col.addWidget(self.size_value, 3, 2)

        caption_buttons = QHBoxLayout()
        caption_buttons.setSpacing(8)
        self.reset_caption_button = GlassButton("Сбросить положение")
        self.apply_all_button = GlassButton("Применить ко всем")
        caption_buttons.addWidget(self.reset_caption_button)
        caption_buttons.addWidget(self.apply_all_button)
        caption_col.addLayout(caption_buttons, 4, 0, 1, 3)

        controls_l.addLayout(crop_col, 1)
        controls_l.addWidget(Separator())
        controls_l.addLayout(caption_col, 1)
        right.addWidget(controls)

        export_panel, export_l = make_panel(QHBoxLayout)
        self.format_label = label("", "muted")
        self.format_label.setAlignment(Qt.AlignmentFlag.AlignRight
                                       | Qt.AlignmentFlag.AlignVCenter)
        self.effects_strip = EffectStrip(tiles=True)
        self.effect_editor = EffectEditor()
        self.fx_stack = QStackedWidget()
        self.fx_stack.addWidget(self.effects_strip)
        self.fx_stack.addWidget(self.effect_editor)
        self.export_button = GlassButton("Экспорт PDF", primary=True)
        self.export_button.setFixedWidth(180)
        self.print_button = GlassButton("Печать…")
        self.print_button.setFixedWidth(180)
        buttons_col = QVBoxLayout()
        buttons_col.setSpacing(6)
        buttons_col.addWidget(self.export_button)
        buttons_col.addWidget(self.print_button)
        export_l.addWidget(self.fx_stack, 1)
        export_l.addWidget(self.cancel_button_make())
        export_l.addLayout(buttons_col)
        right.addWidget(export_panel)

        # --- низ окна
        bottom = QVBoxLayout()
        bottom.setContentsMargins(PAD, 0, PAD, 0)
        bottom.setSpacing(6)
        self.status = label("Добавьте фотографии", "muted")
        self.progress = ThinProgress()
        status_row = QHBoxLayout()
        status_row.setSpacing(12)
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.format_label)
        bottom.addLayout(status_row)
        bottom.addWidget(self.progress)
        root.addSpacing(2)
        root.addLayout(bottom)

        self.update_interaction_state()
        self.preview.hints_enabled = bool(SETTINGS["hints"])
        self.refresh_effect_strip()
        self.refresh_effect_thumbs()
        self.build_menu()
        self.update_format_label()

    def cancel_button_make(self):
        self.cancel_button = GlassButton("Отменить")
        self.cancel_button.setFixedWidth(130)
        self.cancel_button.hide()
        return self.cancel_button

    def connect_signals(self):
        self.add_button.clicked.connect(self.add_folder)
        self.clear_button.clicked.connect(self.clear_files)
        self.list.currentRowChanged.connect(self.on_row)

        self.style_combo.activated.connect(self.on_style_selected)
        self.orient.changed.connect(self.on_orientation)
        self.save_style_button.clicked.connect(self.save_custom_style)
        self.delete_style_button.clicked.connect(self.delete_custom_style)
        self.orient_all_button.clicked.connect(self.orientation_to_all)
        self.orient_auto_button.clicked.connect(self.orientation_auto_all)
        self.custom_toggle.clicked.connect(self.toggle_custom_panel)

        for slider in (self.h_slider, self.v_slider, self.z_slider):
            slider.valueChanged.connect(self.on_crop_slider)
        self.reset_button.clicked.connect(self.reset_crop)
        self.center_button.clicked.connect(self.auto_center)

        self.caption_edit.textChanged.connect(self.on_caption_text)
        self.font_combo.activated.connect(self.on_font_selected)
        self.size_slider.valueChanged.connect(self.on_size_slider)
        self.reset_caption_button.clicked.connect(self.reset_caption)
        self.apply_all_button.clicked.connect(self.apply_layout_to_all)

        self._fx_timer = QTimer(self)
        self._fx_timer.setSingleShot(True)
        self._fx_timer.setInterval(40)
        self._fx_timer.timeout.connect(self.refresh_effect)
        self.effects_strip.selected.connect(self._select_effect_with_undo)
        self.effects_strip.favToggled.connect(self.toggle_effect_fav)
        self.effects_strip.editRequested.connect(self.open_effect_editor)
        self.effect_editor.changed.connect(self.on_effect_params)
        self.effect_editor.closed.connect(self.close_effect_editor)

        self.preview.rotateRequested.connect(self.rotate_photo)
        self.preview.cropEdited.connect(self.on_preview_crop)
        self.preview.zoomEdited.connect(self.on_preview_zoom)
        self.preview.captionSizeEdited.connect(self.on_preview_size)
        self.preview.editStarted.connect(self._remember_undo)
        self.preview.addRequested.connect(self.show_add_menu)

        self.export_button.clicked.connect(self.start_export)
        self.print_button.clicked.connect(self.open_print)
        self.cancel_button.clicked.connect(self.cancel_event.set)

        self.bus.loaded.connect(self.on_loaded)
        self.bus.load_done.connect(self.on_load_done)
        self.bus.fonts.connect(self.on_fonts)
        self.bus.export_progress.connect(self.on_export_progress)
        self.bus.export_done.connect(self.on_export_done)
        self.bus.export_error.connect(self.on_export_error)
        self.bus.export_cancelled.connect(self.on_export_cancelled)
        self.bus.batch_progress.connect(self.on_batch_progress)
        self.bus.batch_done.connect(self.on_batch_done)
        self.bus.batch_error.connect(self.on_batch_error)

    # ---------- стиль и ориентация ----------

    def style_for(self, item):
        return self.style_obj.oriented(item.orientation == "landscape")

    def update_format_label(self):
        st = self.style_for(self.cur) if self.cur else self.style_obj
        if st.borderless:
            page_w, page_h, bleed = page_dims(st)
            u = unit_suffix()
            text = (f"Обрез {fmt_mm(st.w)} × {fmt_mm(st.h)} {u}  ·  "
                    f"вылет {fmt_mm(bleed)} {u} (лист {fmt_mm(page_w)} × "
                    f"{fmt_mm(page_h)} {u})  ·  качество 100%")
        else:
            u = unit_suffix()
            text = (f"PDF {fmt_mm(st.w)} × {fmt_mm(st.h)} {u}  ·  "
                    f"фото {fmt_mm(st.pw)} × {fmt_mm(st.ph)} {u}  ·  "
                    f"качество 100%")
        self.format_label.setStyleSheet("")
        self.format_label.setText(text)

    def update_orientation_ui(self):
        square = (self.style_obj.no_orientation or self.cur is None
                  or self.loading or self.exporting)
        self.orient.setEnabled(not square)
        if self.cur is not None:
            self.orient.set_index(
                1 if self.cur.orientation == "landscape" else 0)

    def set_status(self, text):
        self.status.setText(tr(text))

    def update_interaction_state(self):
        """Единое disabled-состояние всех команд, зависящих от выбранного фото."""
        busy = self.loading or self.exporting
        has_photo = (not busy and self.cur is not None
                     and self.cur.src is not None)
        has_any = any(item.src is not None for item in self.items.values())
        orient_ok = has_photo and not self.style_obj.no_orientation
        pointer = Qt.CursorShape.PointingHandCursor
        arrow = Qt.CursorShape.ArrowCursor

        self.update_orientation_ui()

        for widget, enabled in (
                (self.add_button, not busy),
                (self.clear_button, not busy and bool(self.order)),
                (self.orient_all_button, orient_ok),
                (self.orient_auto_button, orient_ok),
                (self.reset_button, has_photo),
                (self.center_button, has_photo),
                (self.reset_caption_button, has_photo),
                (self.apply_all_button, has_photo),
                (self.export_button, not busy and has_any),
                (self.print_button, not busy and has_any)):
            widget.setEnabled(enabled)
            widget.setCursor(pointer if enabled else arrow)

        for widget, enabled in (
                (self.orient, orient_ok),
                (self.h_slider, has_photo),
                (self.v_slider, has_photo),
                (self.z_slider, has_photo),
                (self.size_slider, has_photo),
                (self.font_combo, has_photo)):
            widget.setEnabled(enabled)
            widget.setCursor(pointer if enabled else arrow)

        self.caption_edit.setEnabled(has_photo)
        for label_widget in self.crop_labels + self.caption_labels:
            label_widget.setEnabled(has_photo)
        self.cancel_button.setEnabled(self.exporting)

    def style_labels(self):
        return ([st.label for st in STYLES]
                + [st.label for st in self.saved_styles]
                + ["Свой размер…"])

    def refresh_style_combo(self, index):
        self.style_combo.blockSignals(True)
        self.style_combo.clear()
        self.style_combo.addItems(self.style_labels())
        self.style_combo.setCurrentIndex(index)
        self.style_combo.blockSignals(False)

    def on_style_selected(self, index):
        built_in = len(STYLES)
        saved = len(self.saved_styles)
        if index >= built_in + saved:
            self.enter_custom()
            return
        if index >= built_in:
            self.enter_custom(index - built_in)
            return

        self.custom_active = False
        self.editing_saved = None
        self.custom_toggle.hide()
        self.show_custom_panel(False)
        self.style_obj = STYLES[index]
        self.after_style_changed()
        logger.info("Выбран стиль: %s", self.style_obj.name)

    def after_style_changed(self):
        self._clear_undo_history()
        for item in self.items.values():
            if item.src is not None:
                item.orientation = self.photo_orientation(item)
            item.layout = list(default_layout(self.style_for(item)))

        if self.cur is not None:
            self.preview.set_style(self.style_for(self.cur), animate=True)
            self.size_slider.setValue(self.cur.layout[2] * 1000)
            self.size_value.setText(str(round(self.cur.layout[2] * 1000)))

        self.update_interaction_state()
        self.update_format_label()
        self._schedule_autosave()

    # ---------- свой размер ----------

    def set_custom_info(self, text, error=True):
        """Сообщение о проблеме выводится в нижней панели красным."""
        self.format_label.setText(text)
        self.format_label.setStyleSheet(
            f"color: {T.css['error']};" if error else "")

    def fill_custom_fields(self, st):
        values = {"w": st.w, "h": st.h, "left": st.left, "right": st.right,
                  "top": st.top, "bottom": st.bottom}
        for key, value in values.items():
            field = self.custom_fields[key]
            field.blockSignals(True)
            field.setValue(value)
            field.blockSignals(False)

    def build_custom_style(self):
        keys = ("w", "h", "left", "right", "top", "bottom")
        values = [self.custom_fields[k].value() for k in keys]
        if any(v is None for v in values):
            self.set_custom_info("Заполните все поля")
            return None

        w, h, left, right, top, bottom = values
        if w <= 0 or h <= 0:
            self.set_custom_info("Укажите ширину и высоту")
            return None
        if w > MAX_STYLE_SIDE_MM or h > MAX_STYLE_SIDE_MM:
            self.set_custom_info(
                f"Слишком большой кадр: каждая сторона — не больше "
                f"{fmt_mm(MAX_STYLE_SIDE_MM)} {unit_suffix()}")
            return None

        pw = round(w - left - right, 3)
        ph = round(h - top - bottom, 3)
        if pw < 5 or ph < 5:
            self.set_custom_info(
                f"Поля слишком большие: на фото остаётся "
                f"{fmt_mm(pw)} × {fmt_mm(ph)} {unit_suffix()}")
            return None

        name = self.name_edit.text().strip() or "Свой размер"
        return FrameStyle(name, w, h, left, right, top, bottom, pw, ph)

    def enter_custom(self, saved_index=None):
        self.editing_saved = saved_index

        if saved_index is not None:
            base = self.saved_styles[saved_index]
            self.fill_custom_fields(base)
            self.name_edit.setText(base.name)
        else:
            self.name_edit.clear()
            if self.custom_style is None:
                base = (self.style_for(self.cur) if self.cur is not None
                        else self.style_obj)
                self.fill_custom_fields(base)

        self.delete_style_button.setVisible(saved_index is not None)

        style = self.build_custom_style()
        if style is None:
            self.fill_custom_fields(STYLES[0])
            style = self.build_custom_style()

        self.custom_style = style
        self.custom_active = True
        self.style_obj = style
        self.custom_toggle.show()
        # новый размер открыт для ввода, сохранённый — свёрнут
        self.show_custom_panel(saved_index is None)
        self.after_style_changed()
        logger.info("Свой размер: %s", style.name)

    def on_custom_changed(self):
        style = self.build_custom_style()
        if style is None:
            return
        self.custom_style = style
        if not self.custom_active:
            return
        self.style_obj = style
        if self.cur is not None:
            self.preview.set_style(self.style_for(self.cur), animate=True)
        self.update_format_label()

    def save_custom_style(self):
        name = self.name_edit.text().strip()
        if not name:
            self.set_custom_info("Введите название стиля")
            self.name_edit.setFocus()
            return
        if name.lower() in {st.name.lower() for st in STYLES}:
            self.set_custom_info("Это название занято встроенным стилем")
            return

        style = self.build_custom_style()
        if style is None:
            return
        style.name = name

        clash = [i for i, st in enumerate(self.saved_styles)
                 if st.name.lower() == name.lower()]
        index = self.editing_saved

        if index is None:
            if clash:
                index = clash[0]
                self.saved_styles[index] = style
            else:
                self.saved_styles.append(style)
                index = len(self.saved_styles) - 1
        else:
            if clash and clash[0] != index:
                self.set_custom_info("Стиль с таким названием уже есть")
                return
            self.saved_styles[index] = style

        write_saved_styles(self.saved_styles)
        self.editing_saved = index
        self.custom_style = style
        self.custom_active = True
        self.style_obj = style
        self.refresh_style_combo(len(STYLES) + index)
        self.delete_style_button.show()
        self.update_format_label()
        self.custom_toggle.show()
        self.show_custom_panel(False)          # после сохранения убираем поля
        self.set_status(f"Стиль «{name}» сохранён")

    def delete_custom_style(self):
        index = self.editing_saved
        if index is None or index >= len(self.saved_styles):
            return
        name = self.saved_styles[index].name
        answer = msg_question(
            self, "Удалить стиль", f"Удалить сохранённый стиль «{name}»?")
        if answer != QMessageBox.StandardButton.Yes:
            return

        del self.saved_styles[index]
        write_saved_styles(self.saved_styles)
        self.editing_saved = None
        self.refresh_style_combo(0)
        self.on_style_selected(0)
        self.set_status(f"Стиль «{name}» удалён")

    def toggle_custom_panel(self):
        self.show_custom_panel(not self.custom_open)

    def show_custom_panel(self, visible):
        self.custom_open = bool(visible)
        self.custom_toggle.set_expanded(self.custom_open)
        target = (self.custom_panel.sizeHint().height() if visible else 0)
        self._custom_target = target
        if visible:
            self.custom_wrap.show()
        self.custom_anim.stop()
        self.custom_anim.setStartValue(
            min(self.custom_wrap.maximumHeight(), 4000))
        self.custom_anim.setEndValue(target)
        self.custom_anim.start()

    def on_custom_anim_finished(self):
        if self._custom_target == 0:
            self.custom_wrap.hide()

    def photo_orientation(self, item):
        if self.orient_mode:
            return self.orient_mode
        return ("landscape" if item.src.width() > item.src.height()
                else "portrait")

    def apply_orientation_everywhere(self):
        changed = 0
        for item in self.items.values():
            if item.src is None:
                continue
            target = self.photo_orientation(item)
            if item.orientation != target:
                item.orientation = target
                item.h, item.v, item.zoom = 0, 0, 100
                changed += 1
            item.layout = list(default_layout(self.style_for(item)))

        if self.cur is not None:
            self.sync_sliders(animate=True)
            self.preview.set_style(self.style_for(self.cur), animate=True)
            self.preview.set_crop(self.cur.h, self.cur.v, self.cur.zoom)
        self.update_interaction_state()
        self.update_format_label()
        return changed

    def orientation_to_all(self):
        if self.cur is None or self.style_obj.no_orientation:
            return
        self._remember_undo()
        self.orient_mode = self.cur.orientation
        self.apply_orientation_everywhere()
        name = ("горизонтальная" if self.orient_mode == "landscape"
                else "вертикальная")
        self.set_status(f"Ориентация для всех фото: {name}")

    def orientation_auto_all(self):
        if self.style_obj.no_orientation:
            return
        self._remember_undo()
        self.orient_mode = None
        self.apply_orientation_everywhere()
        self.set_status("Ориентация для каждой фото: по самому снимку")

    def on_orientation(self, index):
        item = self.cur
        if item is None or self.style_obj.no_orientation:
            return
        self._remember_undo()
        item.orientation = "landscape" if index == 1 else "portrait"
        item.h, item.v, item.zoom = 0, 0, 100
        item.layout = list(default_layout(self.style_for(item)))

        self.sync_sliders(animate=True)
        self.preview.set_style(self.style_for(item), animate=True)
        self.preview.set_crop(0, 0, 100)
        self.update_format_label()

    # ---------- выбор фото ----------

    def on_row(self, row):
        if 0 <= row < len(self.order):
            item = self.items[self.order[row]]
            if item.src is not None:
                self.select(item)

    def select(self, item):
        self.cur = item
        self.preview.font_path = self.font_path
        self.preview.set_item(item, self.style_for(item),
                              animate_geometry=True)
        self.backdrop.set_image(item.back)
        self.refresh_effect()
        if SETTINGS["fx_thumb_photo"]:
            self.refresh_effect_thumbs()

        self.sync_sliders(animate=False)
        self.caption_edit.blockSignals(True)
        self.caption_edit.setText(item.caption)
        self.caption_edit.blockSignals(False)

        self.update_interaction_state()
        self.update_format_label()

        if self.intro_pending:
            self.intro_pending = False
            self.preview.flash_hint()

        if not self.loading and not self.exporting:
            self.set_status(f"{self.order.index(item.path) + 1} / "
                                f"{len(self.order)}  {item.path.name}")

    def sync_sliders(self, animate):
        item = self.cur
        if item is None:
            return
        self.h_slider.setValue(item.h, animate)
        self.v_slider.setValue(item.v, animate)
        self.z_slider.setValue(item.zoom, animate)
        self.size_slider.setValue(item.layout[2] * 1000, animate)
        self.h_value.setText(str(item.h))
        self.v_value.setText(str(item.v))
        self.z_value.setText(f"{item.zoom}%")
        self.size_value.setText(str(round(item.layout[2] * 1000)))

    # ---------- кадр ----------

    def on_crop_slider(self, _=None):
        item = self.cur
        if item is None:
            return
        self._remember_undo("crop")
        item.h = self.h_slider.value()
        item.v = self.v_slider.value()
        item.zoom = self.z_slider.value()
        self.h_value.setText(str(item.h))
        self.v_value.setText(str(item.v))
        self.z_value.setText(f"{item.zoom}%")
        self.preview.set_crop(item.h, item.v, item.zoom)

    def on_preview_crop(self, h, v):
        self.h_slider.setValue(h, animate=False)
        self.v_slider.setValue(v, animate=False)
        self.h_value.setText(str(h))
        self.v_value.setText(str(v))

    def on_preview_zoom(self, zoom):
        self.z_slider.setValue(zoom, animate=True)
        self.z_value.setText(f"{zoom}%")

    # ---------- эффекты ----------

    def fx_entries(self):
        favs = [e for e in SETTINGS["fx_fav"] if e in EFFECTS]
        order = favs + [e for e in EFFECTS if e not in favs]
        return [(None, "Без эффекта")] + [(e, EFFECT_SHORT.get(
            e, EFFECTS[e]["name"])) for e in order]

    def refresh_effect_strip(self):
        self.effects_strip.set_entries(
            self.fx_entries(), self.effect_id,
            [e for e in SETTINGS["fx_fav"] if e in EFFECTS])

    def thumb_base(self):
        """Основа плиток: тестовая карточка или центр текущего фото."""
        item = self.cur
        if (SETTINGS["fx_thumb_photo"] and item is not None
                and item.src is not None):
            try:
                image = self.fx_source(item)
                side = min(image.size)
                left = (image.width - side) // 2
                top = (image.height - side) // 2
                return image.crop((left, top, left + side, top + side)
                                  ).resize((96, 96), Image.Resampling.LANCZOS)
            except Exception:
                logger.exception("Не удалось подготовить миниатюру эффектов")
        return test_card(96)

    def refresh_effect_thumbs(self, only=None):
        try:
            base = self.thumb_base()
            thumbs = dict(getattr(self, "_fx_thumbs", {})) if only else {}
            for eid in ([only] if only else [None] + list(EFFECTS)):
                if eid is None:
                    image = base
                else:
                    image = apply_effect(base, effect_params(eid),
                                         EFFECTS[eid]["tone"])
                thumbs[eid] = pil_to_qimage(image)
            self._fx_thumbs = thumbs
            self.effects_strip.set_thumbs(thumbs)
        except Exception:
            logger.exception("Ошибка миниатюр эффектов")

    def set_thumb_photo(self, enabled):
        SETTINGS["fx_thumb_photo"] = bool(enabled)
        save_settings()
        self.refresh_effect_thumbs()

    def on_effect_selected(self, eid):
        self.effect_id = eid if eid in EFFECTS else None
        self.effects_strip.set_active(self.effect_id)
        if self.effect_id is None:
            self.close_effect_editor()
        self.refresh_effect()
        if self.effect_id is None:
            self.set_status("Эффект выключен")
        else:
            self.set_status(
                f"Эффект: {EFFECTS[self.effect_id]['name']} "
                f"(ещё раз нажмите — настройки)")
        self._schedule_autosave()

    def toggle_effect_fav(self, eid):
        if eid not in EFFECTS:
            return
        favs = [e for e in SETTINGS["fx_fav"] if e in EFFECTS]
        if eid in favs:
            favs.remove(eid)
        else:
            favs.insert(0, eid)
        SETTINGS["fx_fav"] = favs
        save_settings()
        self.refresh_effect_strip()
        self.effects_strip.set_active(self.effect_id)

    def open_effect_editor(self, eid=None):
        eid = eid or self.effect_id
        if eid not in EFFECTS:
            return
        if self.effect_id != eid:
            self.on_effect_selected(eid)
        self.effect_editor.open(eid, effect_params(eid),
                                effect_default_params(eid))
        self.fx_stack.setCurrentWidget(self.effect_editor)

    def close_effect_editor(self):
        if self.fx_stack.currentWidget() is self.effect_editor:
            self.fx_stack.setCurrentWidget(self.effects_strip)
            save_settings()

    def on_effect_params(self, eid, params):
        self._remember_undo("effect_params")
        SETTINGS["fx_params"][eid] = {k: int(v) for k, v in params.items()}
        self.refresh_effect_thumbs(only=eid)
        if eid == self.effect_id:
            self._fx_timer.start()

    def fx_source(self, item):
        """Уменьшенная копия исходника (PIL) для пересчёта эффекта."""
        key = (item.path, item.rot)
        if self._fx_source is None or self._fx_source[0] != key:
            image = rotate_pil(load_reduced(item.path, PREVIEW_SOURCE_SIZE),
                               item.rot)
            self._fx_source = (key, image)
        return self._fx_source[1]

    def refresh_effect(self):
        item, eid = self.cur, self.effect_id
        if item is None or item.src is None:
            self.preview.set_effect(None, None, None)
            return
        adjust = normalize_adjust(getattr(item, "adjust", None))
        if eid is None and adjust_is_default(adjust):
            self.preview.set_effect(None, None, None)
            return
        try:
            result = self.fx_source(item)
            if eid is not None:
                params = effect_params(eid)
                result = fx_color(result, params, EFFECTS[eid]["tone"])
            result = apply_adjustments(result, adjust)
            image = pil_to_qimage(result)
        except Exception:
            logger.exception("Ошибка применения эффекта")
            self.preview.set_effect(None, None, None)
            self.set_status("Не удалось применить эффект, см. лог")
            return
        self.preview.set_effect(item, image,
                                effect_params(eid) if eid is not None else None)

    def effect_job(self):
        if self.effect_id is None:
            return None
        return {"params": effect_params(self.effect_id),
                "tone": EFFECTS[self.effect_id]["tone"]}

    # ---------- верхнее меню ----------

    def add_action(self, menu, text, slot, shortcut=None):
        original = text
        action = QAction(tr(text), self)
        bind_i18n(action, original)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(lambda checked=False: slot())
        menu.addAction(action)
        return action

    def add_toggle(self, menu, text, checked, slot):
        original = text
        action = QAction(tr(text), self)
        bind_i18n(action, original)
        action.setCheckable(True)
        action.setChecked(checked)
        action.toggled.connect(slot)
        menu.addAction(action)
        return action

    def add_choice(self, menu, group, text, checked, slot):
        original = text
        action = QAction(tr(text), self)
        bind_i18n(action, original)
        action.setCheckable(True)
        action.setChecked(checked)
        group.addAction(action)
        action.triggered.connect(lambda checked=False: slot())
        menu.addAction(action)
        return action

    def build_menu(self):
        bar = self.menuBar()

        file_menu = add_menu_tr(bar, "Файл")
        self.add_action(file_menu, "Добавить фото…", self.add_files, "Ctrl+O")
        self.add_action(file_menu, "Добавить папку…", self.add_folder,
                        "Ctrl+Shift+O")
        file_menu.addSeparator()
        self.add_action(file_menu, "Открыть проект…", self.open_project,
                        "Ctrl+Shift+P")
        self.add_action(file_menu, "Сохранить проект", self.save_project,
                        "Ctrl+S")
        self.add_action(file_menu, "Сохранить проект как…",
                        lambda: self.save_project(True), "Ctrl+Shift+S")
        file_menu.addSeparator()
        self.add_action(file_menu, "Сохранить проект одним файлом…",
                        self.save_project_pack)
        self.add_action(file_menu, "Открыть проект одним файлом…",
                        self.open_project_pack)
        self.recent_menu = add_menu_tr(file_menu, "Недавние проекты")
        file_menu.addSeparator()
        self.add_action(file_menu, "Экспорт в PDF…", self.start_export,
                        "Ctrl+E")
        self.add_action(file_menu, "Печать…", self.open_print, "Ctrl+P")
        self.add_action(file_menu, "Экспорт текущей карточки…",
                        lambda: self.start_export(True), "Ctrl+Shift+E")
        self.add_action(file_menu, "Экспорт текущей карточки в изображение…",
                        self.export_current_image)
        self.add_action(file_menu, "Пакетный экспорт изображений…",
                        self.export_images_dialog)
        self.add_action(file_menu, "Экспорт изображений в ZIP…",
                        self.export_zip_dialog)
        self.add_action(file_menu, "Экспорт печатного листа…",
                        self.export_sheet_dialog)
        self.add_action(file_menu, "Копировать карточку в буфер",
                        self.copy_current_card, "Ctrl+Shift+C")
        file_menu.addSeparator()
        self.add_action(file_menu, "Очистить список", self.clear_files,
                        "Ctrl+Shift+Del")
        file_menu.addSeparator()
        self.add_action(file_menu, "Выход", self.close, "Ctrl+Q")

        edit_menu = add_menu_tr(bar, "Правка")
        self.undo_action = self.add_action(edit_menu, "Отменить",
                                           self.undo, "Ctrl+Z")
        self.redo_action = self.add_action(edit_menu, "Повторить",
                                           self.redo, "Ctrl+Y")
        self.undo_action.setEnabled(False)
        self.redo_action.setEnabled(False)
        edit_menu.addSeparator()
        self.add_action(edit_menu, "Повернуть фото", self.rotate_photo, "R")
        self.add_action(edit_menu, "Повернуть фото влево",
                        self.rotate_photo_left, "Shift+R")
        self.add_action(edit_menu, "Сбросить кадрирование", self.reset_crop,
                        "Ctrl+0")
        self.add_action(edit_menu, "Центрировать по объекту",
                        self.auto_center)
        self.add_action(edit_menu, "Центрировать по лицу",
                        self.auto_center_face)
        edit_menu.addSeparator()
        self.add_action(edit_menu, "Настроить эффект…",
                        lambda: self.open_effect_editor(self.effect_id),
                        "Ctrl+Shift+F")
        self.add_action(edit_menu, "Выключить эффект",
                        lambda: self._select_effect_with_undo(None))
        self.add_action(edit_menu, "Цветокоррекция…",
                        self.open_adjust_dialog, "Ctrl+Shift+B")
        looks_menu = add_menu_tr(edit_menu, "Цветовые сценарии")
        for look_label, look_values in COLOR_LOOKS:
            self.add_action(
                looks_menu, look_label,
                lambda label=look_label, values=look_values:
                self.apply_color_look(label, values))
        self.add_action(edit_menu, "Подпись автора (водяной знак)…",
                        self.set_watermark_dialog)
        self.add_action(edit_menu, "Положение водяного знака…",
                        self.set_watermark_position_dialog)
        self.add_action(edit_menu, "Прозрачность водяного знака…",
                        self.set_watermark_opacity_dialog)
        self.add_action(edit_menu, "Подписи по шаблону…",
                        self.apply_caption_template_dialog)
        edit_menu.addSeparator()
        self.add_action(edit_menu, "Применить ориентацию ко всем фото",
                        self.orientation_to_all)
        self.add_action(edit_menu, "Ориентация по снимку для всех (авто)",
                        self.orientation_auto_all)
        self.add_action(edit_menu, "Применить положение подписи ко всем",
                        self.apply_layout_to_all)
        self.add_action(edit_menu, "Переместить фото выше",
                        lambda: self.move_current_photo(-1), "Alt+Up")
        self.add_action(edit_menu, "Переместить фото ниже",
                        lambda: self.move_current_photo(1), "Alt+Down")
        sort_menu = add_menu_tr(edit_menu, "Сортировать фотографии")
        self.add_action(sort_menu, "По имени: А → Я",
                        lambda: self.sort_photos("name_asc"))
        self.add_action(sort_menu, "По имени: Я → А",
                        lambda: self.sort_photos("name_desc"))
        self.add_action(sort_menu, "Сначала новые (дата файла)",
                        lambda: self.sort_photos("date_new"))
        self.add_action(sort_menu, "Сначала старые (дата файла)",
                        lambda: self.sort_photos("date_old"))
        self.add_action(edit_menu, "Добавить/убрать из избранного",
                        self.toggle_favorite, "Ctrl+D")
        edit_menu.addSeparator()
        self.add_action(edit_menu, "Удалить выбранное фото",
                        self.remove_current_photo, "Del")

        view_menu = add_menu_tr(bar, "Вид")
        self.add_action(view_menu, "Увеличить фото",
                        lambda: self.zoom_photo(10), "Ctrl+=")
        self.add_action(view_menu, "Уменьшить фото",
                        lambda: self.zoom_photo(-10), "Ctrl+-")
        self.add_action(view_menu, "Сбросить масштаб фото",
                        lambda: self.zoom_photo(None))
        view_menu.addSeparator()
        self.add_action(view_menu, "Предыдущее фото",
                        lambda: self.step_photo(-1), "PgUp")
        self.add_action(view_menu, "Следующее фото",
                        lambda: self.step_photo(1), "PgDown")
        view_menu.addSeparator()
        self.add_toggle(view_menu, "Список фото", True,
                        self.left_panel.setVisible)
        self.add_toggle(view_menu, "Панель кадра и подписи", True,
                        self.controls_panel.setVisible)
        self.add_toggle(view_menu, "Только избранные", False,
                        self.set_favorites_only)
        self.add_action(view_menu, "Информация о фото…",
                        self.show_photo_info)
        self.add_action(view_menu, "Найти фото по имени…",
                        self.find_photo_dialog, "Ctrl+F")
        view_menu.addSeparator()
        self.add_action(view_menu, "На весь экран", self.toggle_fullscreen,
                        "F11")

        styles_menu = add_menu_tr(bar, "Стили")
        self.add_action(styles_menu, "Свой размер…", self.goto_custom)
        styles_menu.addSeparator()
        self.add_action(styles_menu, "Сохранить пресет оформления…",
                        self.save_style_preset_dialog)
        self.add_action(styles_menu, "Применить пресет оформления…",
                        self.apply_style_preset_dialog)
        self.add_action(styles_menu, "Экспортировать пресеты…",
                        self.export_style_presets_dialog)
        self.add_action(styles_menu, "Импортировать пресеты…",
                        self.import_style_presets_dialog)
        styles_menu.addSeparator()
        self.add_action(styles_menu, "Импортировать стили…",
                        self.import_styles)
        self.add_action(styles_menu, "Экспортировать стили…",
                        self.export_styles)
        styles_menu.addSeparator()
        self.add_action(styles_menu, "Папка со своими шрифтами",
                        self.open_fonts_dir)

        options_menu = add_menu_tr(bar, "Параметры")
        units_menu = add_menu_tr(options_menu, "Единицы измерения")
        units_group = QActionGroup(self)
        units_group.setExclusive(True)
        for code, title in (("mm", "Миллиметры (мм)"),
                            ("cm", "Сантиметры (см)"),
                            ("in", "Дюймы (дюйм)"),
                            ("px", f"Пиксели (px, {EXPORT_DPI} DPI)"),
                            ("pt", "Пункты (pt)")):
            self.add_choice(units_menu, units_group, title, code == UNIT,
                            lambda c=code: self.set_unit_code(c))

        theme_menu = add_menu_tr(options_menu, "Тема")
        theme_group = QActionGroup(self)
        theme_group.setExclusive(True)
        for mode, title in (("system", "Как в системе"),
                            ("light", "Светлая"), ("dark", "Тёмная")):
            self.add_choice(theme_menu, theme_group, title,
                            mode == SETTINGS["theme"],
                            lambda m=mode: self.set_theme_mode(m))
        self.language_menu = add_menu_tr(options_menu, "Язык / Language")
        self._build_language_menu()

        options_menu.addSeparator()
        self.add_action(options_menu, "Вылет для кадров без рамки…",
                        self.ask_bleed)
        self.add_toggle(options_menu, "Подсказки на фото",
                        bool(SETTINGS["hints"]), self.set_hints)
        self.add_toggle(options_menu, "Плитки эффектов на моём фото",
                        bool(SETTINGS["fx_thumb_photo"]),
                        self.set_thumb_photo)
        options_menu.addSeparator()
        self.add_action(options_menu, "Открыть папку программы",
                        lambda: self.open_path(SCRIPT_DIR))

        help_menu = add_menu_tr(bar, "Помощь")
        self.add_action(help_menu, "Примеры", self.open_examples)
        self.add_action(help_menu, "Горячие клавиши", self.show_hotkeys,
                        "F1")
        self.add_action(help_menu, "Как пользоваться", self.show_howto)
        self.add_action(help_menu, "Инструкция для новичка…",
                        self.show_onboarding)
        self.add_action(help_menu, "Диагностика…", self.show_diagnostics)
        self.add_action(help_menu, "Создать тестовый печатный лист…",
                        self.export_test_sheet_dialog)
        help_menu.addSeparator()
        self.add_action(help_menu, "Открыть лог",
                        lambda: self.open_path(LOG_FILE))
        self.add_action(help_menu, "О программе", self.show_about)
        self._rebuild_recent_menu()

    # ---------- тема, единицы, параметры ----------

    def _build_language_menu(self):
        self.language_menu.clear()
        group = QActionGroup(self)
        group.setExclusive(True)
        current = i18n.current_language()
        for code, title in i18n.language_names().items():
            self.add_choice(self.language_menu, group, title,
                            code == current,
                            lambda c=code: self.set_language(c))

    def set_language(self, code):
        i18n.set_language(code)
        SETTINGS["language"] = i18n.current_language()
        save_settings()
        apply_registered_translations()
        self.name_edit.setPlaceholderText(tr("Название стиля, чтобы сохранить"))
        if hasattr(self, "language_menu"):
            self._build_language_menu()
        self.update_format_label()
        self.set_status(tr("Добавьте фотографии") if self.cur is None
                            else self.cur.path.name)

    def set_theme_mode(self, mode, save=True):
        if self._theming:
            return
        self._theming = True
        try:
            SETTINGS["theme"] = mode
            apply_app_theme(mode)
            for combo in self.findChildren(GlassCombo):
                combo.apply_theme()
            for widget in self.findChildren(QWidget):
                widget.update()
            self.backdrop.update()
            self.update_format_label()
            if save:
                save_settings()
            logger.info("Тема: %s (тёмная: %s)", mode, T.dark)
        finally:
            self._theming = False

    def on_system_scheme_changed(self, *_):
        if SETTINGS["theme"] == "system":
            self.set_theme_mode("system", save=False)

    def set_unit_code(self, code):
        set_unit(code)
        SETTINGS["unit"] = code
        save_settings()
        self.refresh_units()

    def refresh_units(self):
        suffix = unit_suffix()
        for caption, base in self.custom_titles.values():
            caption.setText(f"{base}, {suffix}")
        for field in self.custom_fields.values():
            field.refresh_text()
        self.refresh_style_combo(self.style_combo.currentIndex())
        self.update_format_label()

    def ask_bleed(self):
        digits = max(1, UNITS[UNIT][2])
        value, ok = dlg_get_double(
            self, "Вылет",
            f"Вылет для кадров без рамки, {unit_suffix()}:",
            round(BLEED_MM / unit_factor(), digits), 0.0, 100000.0, digits)
        if not ok:
            return
        set_bleed(value * unit_factor())
        save_settings()
        self.update_format_label()
        self.set_status(
            f"Вылет: {fmt_mm(BLEED_MM)} {unit_suffix()}")

    def set_hints(self, enabled):
        SETTINGS["hints"] = bool(enabled)
        self.preview.hints_enabled = bool(enabled)
        save_settings()

    def open_path(self, path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def open_fonts_dir(self):
        try:
            FONTS_DIR.mkdir(exist_ok=True)
        except Exception:
            logger.exception("Не удалось создать папку шрифтов")
        self.open_path(FONTS_DIR)
        self.set_status("Новые шрифты появятся после перезапуска")

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def zoom_photo(self, delta):
        if self.cur is None:
            return
        value = 100 if delta is None else self.z_slider.value() + delta
        self.z_slider.setValue(value, animate=True, emit=True)

    def step_photo(self, direction):
        if not self.order:
            return
        row = max(0, min(len(self.order) - 1,
                         self.list.currentRow() + direction))
        self.list.setCurrentRow(row)

    def goto_custom(self):
        index = len(STYLES) + len(self.saved_styles)
        self.style_combo.setCurrentIndex(index)
        self.on_style_selected(index)

    # ---------- свои стили: импорт и экспорт ----------

    def export_styles(self):
        if not self.saved_styles:
            msg_information(self, "Экспорт стилей",
                                    "Сохранённых стилей пока нет.")
            return
        target, _ = QFileDialog.getSaveFileName(
            self, "Экспорт стилей", "custom_styles.json", "JSON (*.json)")
        if not target:
            return
        write_saved_styles(self.saved_styles, Path(target))
        self.set_status(f"Стили сохранены: {Path(target).name}")

    def import_styles(self):
        source, _ = QFileDialog.getOpenFileName(
            self, "Импорт стилей", "", "JSON (*.json)")
        if not source:
            return
        incoming = load_saved_styles(Path(source))
        if not incoming:
            msg_information(self, "Импорт стилей",
                                    "В файле нет подходящих стилей.")
            return

        built_in = {st.name.lower() for st in STYLES}
        added = 0
        for style in incoming:
            if style.name.lower() in built_in:
                continue
            same = [i for i, st in enumerate(self.saved_styles)
                    if st.name.lower() == style.name.lower()]
            if same:
                self.saved_styles[same[0]] = style
            else:
                self.saved_styles.append(style)
            added += 1

        write_saved_styles(self.saved_styles)
        self.refresh_style_combo(self.style_combo.currentIndex())
        self.set_status(f"Импортировано стилей: {added}")

    # ---------- удаление фото ----------

    def remove_current_photo(self):
        if self.loading or self.exporting or self.cur is None:
            return
        self._clear_undo_history()
        row = self.order.index(self.cur.path)
        path = self.order.pop(row)
        del self.items[path]
        self.pending_state.pop(path, None)
        self.cur = None
        self.preview.item = None
        self.list.takeItem(row)

        if self.order:
            self.list.setCurrentRow(min(row, len(self.order) - 1))
        else:
            self.preview.update()
            self.backdrop.set_image(None)
            self.intro_pending = True
            self.set_status("Добавьте фотографии")
            self.update_format_label()
        self.update_interaction_state()

    # ---------- проект ----------

    def style_spec(self):
        st = self.style_obj
        if self.custom_active:
            return {"kind": "custom", "name": st.name, "w": st.w, "h": st.h,
                    "left": st.left, "right": st.right, "top": st.top,
                    "bottom": st.bottom}
        return {"kind": "builtin", "name": st.name}

    def restore_style(self, spec):
        kind = spec.get("kind")
        if kind == "builtin":
            for index, st in enumerate(STYLES):
                if st.name == spec.get("name"):
                    self.style_combo.setCurrentIndex(index)
                    self.on_style_selected(index)
                    return
        elif kind == "custom":
            try:
                w, h, left, right, top, bottom = (
                    float(spec[k]) for k in
                    ("w", "h", "left", "right", "top", "bottom"))
            except Exception:
                return
            if not style_values_valid(w, h, left, right, top, bottom):
                return
            style = FrameStyle(spec.get("name") or "Свой размер", w, h, left,
                               right, top, bottom, round(w - left - right, 3),
                               round(h - top - bottom, 3))
            self.fill_custom_fields(style)
            self.custom_style = style
            index = len(STYLES) + len(self.saved_styles)
            self.style_combo.setCurrentIndex(index)
            self.enter_custom()

    def _remember_recent_project(self, path):
        try:
            raw = str(Path(path).resolve())
        except Exception:
            raw = str(path)
        recent = [p for p in SETTINGS.get("recent_projects", [])
                  if isinstance(p, str) and p != raw]
        SETTINGS["recent_projects"] = ([raw] + recent)[:8]
        save_settings()
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self):
        menu = getattr(self, "recent_menu", None)
        if menu is None:
            return
        menu.clear()
        recent = [p for p in SETTINGS.get("recent_projects", [])
                  if isinstance(p, str)]
        if not recent:
            action = menu.addAction("Нет недавних проектов")
            action.setEnabled(False)
            return
        for raw in recent:
            action = menu.addAction(Path(raw).name)
            action.setToolTip(raw)
            action.triggered.connect(
                lambda checked=False, p=raw: self.open_recent(p))

    def _autosave_now(self):
        if self.loading or self.exporting or not self.order:
            return
        try:
            write_text_atomic(
                AUTOSAVE_FILE, json.dumps(self.project_data(),
                                          ensure_ascii=False, indent=2))
        except Exception:
            logger.exception("Не удалось автосохранить сессию")

    def _schedule_autosave(self):
        if (os.environ.get("POLAROID_NO_RECOVERY") != "1"
                and hasattr(self, "_autosave_timer") and not self.loading
                and not self.exporting and self.order
                and not getattr(self, "_undo_restoring", False)):
            self._autosave_timer.start()

    def _delete_autosave(self):
        if hasattr(self, "_autosave_timer"):
            self._autosave_timer.stop()
        try:
            AUTOSAVE_FILE.unlink()
        except OSError:
            pass

    def _offer_autosave(self):
        if (os.environ.get("POLAROID_NO_RECOVERY") == "1"
                or not AUTOSAVE_FILE.exists()
                or self.loading or self.exporting or self.order):
            return
        answer = msg_question(
            self, "Восстановление сессии",
            "Найдена несохранённая сессия Polaroid Tool.\n"
            "Восстановить фотографии и настройки?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if answer == QMessageBox.StandardButton.Yes:
            self.open_project(AUTOSAVE_FILE, remember=False)
        else:
            self._delete_autosave()

    def _offer_onboarding(self):
        if (os.environ.get("POLAROID_NO_RECOVERY") == "1"
                or SETTINGS.get("onboarding_seen")
                or self.loading or self.exporting or self.order
                or AUTOSAVE_FILE.exists()):
            return
        self.show_onboarding()

    def show_onboarding(self):
        """Показывает инструкцию первого запуска и запоминает показ."""
        if self.loading or self.exporting:
            return
        dialog = WelcomeDialog(self)
        result = dialog.exec()
        SETTINGS["onboarding_seen"] = True
        save_settings()
        if result == WelcomeDialog.PHOTOS:
            QTimer.singleShot(0, self.add_files)
        elif result == WelcomeDialog.EXAMPLES:
            samples = load_samples()
            if samples:
                self.start_loading(samples[:min(4, len(samples))])

    def project_data(self):
        items = []
        for path in self.order:
            it = self.items[path]
            if it.src is None:
                continue
            items.append({"path": str(path), "h": it.h, "v": it.v,
                          "zoom": it.zoom, "caption": it.caption,
                          "layout": list(it.layout),
                          "orientation": it.orientation, "rot": it.rot,
                          "favorite": bool(it.favorite),
                          "adjust": dict(it.adjust)})
        current = None
        if self.cur is not None:
            current = [e["path"] for e in items].index(str(self.cur.path)) \
                if any(e["path"] == str(self.cur.path) for e in items) \
                else None
        effect = None
        if self.effect_id is not None:
            effect = {"id": self.effect_id,
                      "params": effect_params(self.effect_id)}
        return {"app": "PolaroidTool", "version": 1,
                "style": self.style_spec(), "orient_mode": self.orient_mode,
                "effect": effect,
                "font": self.font_combo.currentText(), "current": current,
                "watermark": self.watermark_text,
                "watermark_position": self.watermark_position,
                "watermark_opacity": self.watermark_opacity,
                "items": items}

    def save_project(self, save_as=False):
        if not self.order:
            msg_information(self, "Проект",
                                    "Сначала добавьте фотографии.")
            return
        target = self.project_path
        if save_as or target is None:
            chosen, _ = QFileDialog.getSaveFileName(
                self, "Сохранить проект",
                str(target) if target else "project.ptproj", PROJECT_FILTER)
            if not chosen:
                return
            if not chosen.lower().endswith(".ptproj"):
                chosen += ".ptproj"
            target = Path(chosen)
        try:
            write_text_atomic(
                target, json.dumps(self.project_data(), ensure_ascii=False,
                                   indent=2))
        except Exception as error:
            logger.exception("Не удалось сохранить проект")
            msg_critical(self, "Проект",
                                 f"Не удалось сохранить проект: {error}")
            return
        self.project_path = target
        self.setWindowTitle(f"Polaroid Tool — {target.name}")
        self.set_status(f"Проект сохранён: {target.name}")
        self._remember_recent_project(target)
        self._autosave_timer.stop()
        try:
            AUTOSAVE_FILE.unlink()
        except OSError:
            pass

    def open_project(self, path=None, remember=True):
        if self.loading or self.exporting:
            return
        chosen = str(path) if path else ""
        if not chosen:
            chosen, _ = QFileDialog.getOpenFileName(
                self, "Открыть проект", "", PROJECT_FILTER)
        if not chosen:
            return
        try:
            data = json.loads(Path(chosen).read_text(encoding="utf-8"))
            entries = data["items"]
        except Exception as error:
            logger.exception("Не удалось открыть проект")
            msg_critical(self, "Проект",
                                 f"Не удалось открыть проект: {error}")
            return

        self.clear_files()
        self.restore_style(data.get("style") or {})
        self.watermark_text = str(data.get("watermark") or "")[:80]
        self.preview.watermark_text = self.watermark_text
        self.watermark_position = normalize_watermark_position(
            data.get("watermark_position"))
        self.watermark_opacity = normalize_watermark_opacity(
            data.get("watermark_opacity", WATERMARK_OPACITY_DEFAULT))
        self.preview.watermark_position = self.watermark_position
        self.preview.watermark_opacity = self.watermark_opacity
        mode = data.get("orient_mode")
        self.orient_mode = mode if mode in ("portrait", "landscape") else None

        effect = data.get("effect")
        if isinstance(effect, dict) and effect.get("id") in EFFECTS:
            params = effect.get("params")
            if isinstance(params, dict):
                SETTINGS["fx_params"][effect["id"]] = {
                    k: int(params[k]) for k in FX_NEUTRAL
                    if isinstance(params.get(k), (int, float))}
            self.on_effect_selected(effect["id"])
        else:
            self.on_effect_selected(None)

        font = data.get("font")
        if font in self.fonts:
            self.font_combo.setCurrentText(font)
            self.font_path = self.fonts[font]
            self.preview.font_path = self.font_path

        states, paths, missing = {}, [], 0
        for entry in entries:
            try:
                path = Path(entry["path"])
            except Exception:
                continue
            if (not path.exists() or path.suffix.lower() not in SUPPORTED):
                missing += 1
                continue
            if path not in states:
                states[path] = entry
                paths.append(path)

        self.project_path = Path(chosen)
        self.setWindowTitle(f"Polaroid Tool — {self.project_path.name}")
        self.pending_current = None
        current = data.get("current")
        if isinstance(current, int) and 0 <= current < len(entries):
            try:
                self.pending_current = Path(entries[current]["path"])
            except Exception:
                pass
        self.project_missing = missing

        if not paths:
            self.set_status("В проекте нет доступных фотографий")
            return
        if remember:
            self._remember_recent_project(Path(chosen))
        self.start_loading(paths, states)

    # ---------- справка ----------

    def show_hotkeys(self):
        rows = (
            ("Ctrl+O", "Добавить фото"), ("Ctrl+Shift+O", "Добавить папку"),
            ("Ctrl+Z / Ctrl+Y", "Отменить / повторить действие"),
            ("Ctrl+Shift+P", "Открыть проект"), ("Ctrl+S", "Сохранить проект"),
            ("Ctrl+Shift+S", "Сохранить проект как"),
            ("Ctrl+E", "Экспорт в PDF"), ("Ctrl+P", "Печать"),
            ("Ctrl+Shift+E", "Экспорт текущей карточки"),
            ("Ctrl+Shift+Del", "Очистить список"),
            ("R / Shift+R", "Повернуть вправо / влево"),
            ("Ctrl+0", "Сбросить кадрирование"),
            ("Ctrl+Shift+B", "Цветокоррекция фото"),
            ("Alt+Up / Alt+Down", "Переместить фото в списке"),
            ("Ctrl+Shift+F", "Настроить выбранный эффект"),
            ("Del", "Удалить выбранное фото"),
            ("Ctrl+=  /  Ctrl+-", "Масштаб фото"),
            ("PgUp  /  PgDown", "Предыдущее / следующее фото"),
            ("F11", "На весь экран"), ("F1", "Горячие клавиши"),
            ("Ctrl+Q", "Выход"))
        body = "".join(
            f"<tr><td style='padding:3px 18px 3px 0'><b>{k}</b></td>"
            f"<td style='padding:3px 0'>{v}</td></tr>" for k, v in rows)
        mouse = ("<p>Мышь: колесо — масштаб фото, перетаскивание — сдвиг "
                 "фото или подписи, двойной клик по ползунку — сброс.</p>")
        msg_information(
            self, "Горячие клавиши",
            f"<table>{body}</table>{mouse}")

    def show_howto(self):
        msg_information(
            self, "Как пользоваться",
            "<ol>"
            "<li>Добавьте фото: <b>Файл → Добавить фото</b> или папку, "
            "либо перетащите их в окно.</li>"
            "<li>Выберите формат кадра или задайте <b>Свой размер</b> "
            "и сохраните его под именем.</li>"
            "<li>Двигайте фото в кадре и меняйте масштаб, поверните "
            "его круглой кнопкой справа внизу.</li>"
            "<li>При желании добавьте подпись: текст, шрифт, размер.</li>"
            "<li>Ошибочное действие отменяется клавишами "
            "<b>Ctrl+Z</b>, повторяется — <b>Ctrl+Y</b>.</li>"
            "<li>Нажмите <b>Экспорт PDF</b>: каждая карточка на своей "
            "странице. У кадров без рамки добавляется вылет.</li>"
            "<li>Проект можно сохранить и открыть позже: "
            "<b>Файл → Сохранить проект</b>.</li>"
            "</ol>")

    def show_about(self):
        frame_info = FrameClock.instance().source_label()
        msg_about(
            self, "О программе",
            f"<b>Polaroid Tool</b><br>Версия {APP_VERSION}<br><br>"
            "Компоновка и экспорт моментальных фото в PDF.<br><br>"
            f"Кадры: {frame_info}")

    def open_examples(self):
        """Открывает окно с примерами форматов и перемешивает фото."""
        logger.info("Открываю примеры")
        try:
            dialog = ExamplesDialog(self)
        except Exception:
            logger.exception("Не удалось открыть примеры")
            self.set_status("Не удалось открыть примеры, см. лог")
            return
        dialog.exec()
        logger.info("Примеры закрыты")

    def rotate_photo(self):
        """Поворачивает только снимок. Рамка, стиль и подпись не меняются."""
        item = self.cur
        if item is None or item.src is None:
            return

        self._remember_undo()
        item.rot = (item.rot + 1) % 4
        item.src = rotate_qimage(item.src)
        if item.back is not None:
            item.back = rotate_qimage(item.back)
        item.auto = (0, 0)
        item.h, item.v, item.zoom = 0, 0, 100

        row = self.order.index(item.path)
        self.list.item(row).setIcon(QIcon(rounded_pixmap(
            center_square(item.src), THUMB_PX, 22)))

        self.preview.set_crop(0, 0, 100)
        self.sync_sliders(animate=True)
        self.backdrop.set_image(item.back)
        self.refresh_effect()
        if SETTINGS["fx_thumb_photo"]:
            self.refresh_effect_thumbs()
        self.preview.update()

    def rotate_photo_left(self):
        """Поворот снимка против часовой стрелки (рамка и подпись на месте)."""
        item = self.cur
        if item is None or item.src is None:
            return
        self._remember_undo()
        item.rot = (item.rot - 1) % 4
        item.src = rotate_qimage(item.src, -1)
        if item.back is not None:
            item.back = rotate_qimage(item.back, -1)
        item.auto = (0, 0)
        item.h, item.v, item.zoom = 0, 0, 100
        row = self.order.index(item.path)
        self.list.item(row).setIcon(QIcon(rounded_pixmap(
            center_square(item.src), THUMB_PX, 22)))
        self.preview.set_crop(0, 0, 100)
        self.sync_sliders(animate=True)
        self.backdrop.set_image(item.back)
        self.refresh_effect()
        if SETTINGS["fx_thumb_photo"]:
            self.refresh_effect_thumbs()
        self.preview.update()

    def move_current_photo(self, delta):
        item = self.cur
        if (item is None or item.src is None or self.loading or self.exporting
                or len(self.order) < 2):
            return
        row = self.order.index(item.path)
        target = row + int(delta)
        if target < 0 or target >= len(self.order):
            self.set_status("Фото уже в начале списка" if target < 0
                            else "Фото уже в конце списка")
            return
        self.list.blockSignals(True)
        path = self.order.pop(row)
        self.order.insert(target, path)
        entry = self.list.takeItem(row)
        self.list.insertItem(target, entry)
        self.list.setCurrentRow(target)
        self.list.blockSignals(False)
        self.on_row(target)
        self._schedule_autosave()
        self.set_status(f"Фото перемещено: {target + 1} из {len(self.order)}")

    def sort_photos(self, mode):
        if len(self.order) < 2 or self.loading or self.exporting:
            return
        order = list(self.order)
        if mode == "name_asc":
            order.sort(key=lambda p: (p.name.casefold(), str(p).casefold()))
        elif mode == "name_desc":
            order.sort(key=lambda p: (p.name.casefold(), str(p).casefold()),
                       reverse=True)
        elif mode in ("date_new", "date_old"):
            def mtime(p):
                try:
                    return p.stat().st_mtime
                except OSError:
                    return 0
            order.sort(key=mtime, reverse=(mode == "date_new"))
        if order == self.order:
            self.set_status("Порядок фотографий не изменился")
            return
        entries = {}
        self.list.blockSignals(True)
        for path in self.order:
            entries[path] = self.list.takeItem(0)
        self.order[:] = order
        for path in self.order:
            entry = entries[path]
            if entry is not None:
                self.list.addItem(entry)
        if self.cur is not None and self.cur.path in self.order:
            self.list.setCurrentRow(self.order.index(self.cur.path))
        self.list.blockSignals(False)
        if self.cur is not None:
            self.on_row(self.list.currentRow())
        self._schedule_autosave()
        self.set_status("Фотографии отсортированы")

    def apply_color_look(self, label, values):
        item = self.cur
        if item is None or item.src is None or self.loading or self.exporting:
            return
        self._remember_undo()
        item.adjust = normalize_adjust(values)
        self.refresh_effect()
        self._schedule_autosave()
        self.set_status(tr("Цветовой сценарий: ") + tr(label))

    def open_adjust_dialog(self):
        """Живая цветокоррекция текущего фото с отменой и применением ко всем."""
        item = self.cur
        if item is None or item.src is None or self.loading or self.exporting:
            return
        original_all = {p: dict(it.adjust) for p, it in self.items.items()}
        self._remember_undo()
        undo_depth = len(self._undo_stack)
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Цветокоррекция"))
        dialog.setWindowIcon(app_icon())
        dialog.setModal(True)
        dialog.setMinimumWidth(500)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(10)
        hint = QLabel(tr("Двигайте ползунки — предпросмотр обновляется сразу. "
                         "Нажмите «Готово», чтобы сохранить настройки."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        sliders, values = {}, {}
        names = (("brightness", "Яркость"), ("contrast", "Контраст"),
                 ("saturation", "Насыщенность"), ("warmth", "Тепло"))

        def changed(key, value):
            cur = self.cur
            if cur is not item:
                return
            cur.adjust[key] = int(value)
            values[key].setText("0" if value == 0 else f"{value:+d}")
            self.refresh_effect()
            self._schedule_autosave()

        for key, title in names:
            line = QHBoxLayout()
            line.setSpacing(12)
            name_label = QLabel(tr(title))
            name_label.setFixedWidth(130)
            slider = GlassSlider(-100, 100, item.adjust.get(key, 0))
            value_label = QLabel("0" if item.adjust.get(key, 0) == 0
                                 else f"{item.adjust.get(key, 0):+d}")
            value_label.setFixedWidth(44)
            slider.valueChanged.connect(
                lambda v, k=key: changed(k, v))
            sliders[key], values[key] = slider, value_label
            line.addWidget(name_label)
            line.addWidget(slider, 1)
            line.addWidget(value_label)
            layout.addLayout(line)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        reset_btn = GlassButton("Сбросить")
        all_btn = GlassButton("Ко всем фото")
        cancel_btn = GlassButton("Отмена")
        done_btn = GlassButton("Готово", primary=True)
        buttons.addWidget(reset_btn)
        buttons.addWidget(all_btn)
        buttons.addStretch(1)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(done_btn)
        layout.addLayout(buttons)

        def reset_values():
            for k, slider in sliders.items():
                slider.setValue(0, animate=True, emit=True)
                values[k].setText("0")
                item.adjust[k] = 0
            self.refresh_effect()

        def apply_all():
            self._remember_undo()
            snapshot = dict(item.adjust)
            for it in self.items.values():
                if it.src is not None:
                    it.adjust = dict(snapshot)
            self._schedule_autosave()
            self.set_status("Цветокоррекция применена ко всем фото")

        reset_btn.clicked.connect(reset_values)
        all_btn.clicked.connect(apply_all)
        cancel_btn.clicked.connect(dialog.reject)
        done_btn.clicked.connect(dialog.accept)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        if not accepted:
            for path, values_old in original_all.items():
                it = self.items.get(path)
                if it is not None:
                    it.adjust = values_old
            del self._undo_stack[undo_depth:]
            if (self._undo_stack
                    and self._undo_stack[-1] == self._undo_snapshot()):
                self._undo_stack.pop()
            self._update_undo_actions()
            self.refresh_effect()
            self._schedule_autosave()
            return
        self.refresh_effect()
        self._schedule_autosave()
        self.set_status("Цветокоррекция сохранена")

    def set_watermark_dialog(self):
        if not self.order:
            return
        text, ok = dlg_get_text(
            self, "Подпись автора (водяной знак)",
            "Небольшой текст в углу или по центру каждой карточки.\n"
            "Оставьте поле пустым, чтобы убрать водяной знак:",
            text=self.watermark_text)
        if not ok:
            return
        new_text = str(text).strip()[:80]
        if new_text == self.watermark_text:
            return
        self._remember_undo()
        self.watermark_text = new_text
        self.preview.watermark_text = new_text
        self.preview.update()
        self._schedule_autosave()
        self.set_status("Водяной знак: " + new_text if new_text
                        else "Водяной знак убран")

    def set_watermark_position_dialog(self):
        if not self.order:
            return
        labels = [tr(label) for _, label in WATERMARK_POSITIONS]
        try:
            current = WATERMARK_POSITION_CODES.index(
                normalize_watermark_position(self.watermark_position))
        except ValueError:
            current = 0
        choice, ok = dlg_get_item(
            self, "Положение водяного знака",
            "Где размещать подпись автора:", labels, current, False)
        if not ok:
            return
        try:
            pos = WATERMARK_POSITIONS[labels.index(choice)][0]
        except ValueError:
            return
        if pos == self.watermark_position:
            return
        self._remember_undo()
        self.watermark_position = pos
        self.preview.watermark_position = pos
        self.preview.update()
        self._schedule_autosave()
        self.set_status("Положение водяного знака изменено")

    def set_watermark_opacity_dialog(self):
        if not self.order:
            return
        value, ok = dlg_get_int(
            self, "Прозрачность водяного знака",
            "Насколько заметна подпись (25–100 %):",
            normalize_watermark_opacity(self.watermark_opacity), 25, 100, 5)
        if not ok:
            return
        value = normalize_watermark_opacity(value)
        if value == self.watermark_opacity:
            return
        self._remember_undo()
        self.watermark_opacity = value
        self.preview.watermark_opacity = value
        self.preview.update()
        self._schedule_autosave()
        self.set_status(f"Прозрачность водяного знака: {value}%")

    def reset_crop(self):
        item = self.cur
        if item is None:
            return
        self._remember_undo()
        item.h, item.v, item.zoom = 0, 0, 100
        self.sync_sliders(animate=True)
        self.preview.set_crop(0, 0, 100)

    def auto_center(self):
        item = self.cur
        if item is None:
            return
        self._remember_undo()
        item.h, item.v = item.auto
        item.zoom = 100
        self.sync_sliders(animate=True)
        self.preview.set_crop(item.h, item.v, 100)

    # ---------- подпись ----------

    def on_caption_text(self, text):
        if self.cur is not None:
            self._remember_undo("caption_text")
            self.cur.caption = text
            self.preview.update()
            self._show_font_warning(text)

    def on_size_slider(self, value):
        if self.cur is not None:
            self._remember_undo("caption_size")
            self.cur.layout[2] = value / 1000
            self.size_value.setText(str(value))
            self.preview.update()

    def on_preview_size(self, value):
        self.size_slider.setValue(value, animate=False)
        self.size_value.setText(str(value))

    def reset_caption(self):
        item = self.cur
        if item is None:
            return
        self._remember_undo()
        item.layout = list(default_layout(self.style_for(item)))
        self.size_slider.setValue(item.layout[2] * 1000, animate=True)
        self.size_value.setText(str(round(item.layout[2] * 1000)))
        self.preview.update()

    def apply_layout_to_all(self):
        if self.cur is None:
            return
        self._remember_undo()
        source = list(self.cur.layout)
        for item in self.items.values():
            item.layout = list(source)
        self.set_status("Положение и размер подписи применены ко всем")

    def on_fonts(self, fonts):
        global CAPTION_FALLBACK_FONT
        self.fonts = fonts
        self.font_combo.clear()
        self.font_combo.addItems(list(fonts.keys()))
        if fonts:
            default = pick_default_font(fonts)
            CAPTION_FALLBACK_FONT = fonts[default]
            wanted = SETTINGS.get("font", "")
            chosen = wanted if wanted in fonts else default
            self.font_combo.setCurrentText(chosen)
            self.font_path = fonts[chosen]
            self.preview.font_path = self.font_path
            self.preview.update()
            if chosen != wanted:
                SETTINGS["font"] = chosen
                save_settings()

    def on_font_selected(self, index):
        name = self.font_combo.itemText(index)
        if name in self.fonts:
            self.font_path = self.fonts[name]
            self.preview.font_path = self.font_path
            self.preview.update()
            SETTINGS["font"] = name
            save_settings()
            self._schedule_autosave()
            if self.cur is not None:
                self._show_font_warning(self.cur.caption)

    def _show_font_warning(self, text):
        """Сообщает, что выбранный шрифт не содержит часть символов подписи."""
        if not text or not self.font_path:
            return
        if font_supports_text(self.font_path, text):
            return
        chosen_name = self.font_combo.currentText()
        if (CAPTION_FALLBACK_FONT
                and font_supports_text(CAPTION_FALLBACK_FONT, text)):
            self.set_status(
                f"Шрифт «{chosen_name}» не содержит часть символов — "
                f"подпись нарисована запасным шрифтом")
        else:
            self.set_status(
                f"В шрифте «{chosen_name}» нет части символов подписи")

    def font_worker(self):
        try:
            fonts = discover_fonts()
            logger.info("Найдено шрифтов: %s", len(fonts))
        except Exception:
            logger.exception("Ошибка поиска шрифтов")
            fonts = {}
        self.bus.fonts.emit(fonts)

    # ---------- список и загрузка ----------

    def show_add_menu(self):
        """Клик по «+»: выбор между отдельными фото и папкой."""
        menu = QMenu(self)
        files_action = menu.addAction("Выбрать фотографии…")
        files_action.triggered.connect(self.add_files)
        folder_action = menu.addAction("Выбрать папку…")
        folder_action.triggered.connect(self.add_folder)
        self._add_menu = menu
        center = self.preview._add_rect.center().toPoint()
        position = self.preview.mapToGlobal(center)
        position.setY(position.y() - 4)

        def cleanup():
            if getattr(self, "_add_menu", None) is menu:
                self._add_menu = None
            menu.deleteLater()

        menu.aboutToHide.connect(cleanup)
        menu.popup(position)

    def add_folder(self):
        if self.loading or self.exporting:
            return
        folder = QFileDialog.getExistingDirectory(
            self, "Выберите папку с фотографиями")
        if not folder:
            return

        base = Path(folder)
        try:
            found = photos_in_folder(base)
        except Exception:
            logger.exception("Ошибка чтения каталога: %s", folder)
            msg_critical(self, "Ошибка",
                                 "Не удалось прочитать выбранную папку.")
            return

        new_paths = self._new_paths(found)
        if not new_paths:
            self.set_status("Новых фотографий не найдено")
            return

        logger.info("Добавление папки: %s | файлов: %s", folder,
                    len(new_paths))
        self.start_loading(new_paths)

    def _new_paths(self, candidates):
        """Убирает неподдерживаемые, уже добавленные и повторяющиеся пути."""
        result = []
        for path in candidates:
            path = Path(path)
            if (path.suffix.lower() in SUPPORTED and path not in self.items
                    and path not in result):
                result.append(path)
        return result

    def add_files(self):
        if self.loading or self.exporting:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self, "Выберите фотографии", "",
            FILE_DIALOG_FILTER)
        new_paths = self._new_paths(files)
        if not new_paths:
            self.set_status("Новых фотографий не выбрано")
            return
        logger.info("Добавление файлов: %s", len(new_paths))
        self.start_loading(new_paths)

    # ---------- перетаскивание файлов и папок ----------

    def collect_drop_paths(self, urls):
        candidates = []
        for url in urls:
            if not url.isLocalFile():
                continue
            raw = url.toLocalFile()
            if not raw:
                continue
            path = Path(raw)
            try:
                if path.is_dir():
                    candidates.extend(photos_in_folder(path))
                elif path.suffix.lower() in SUPPORTED:
                    candidates.append(path)
            except Exception:
                logger.exception("Не удалось прочитать перетащенный путь: %s",
                                 path)
        return self._new_paths(candidates)

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if (not self.loading and not self.exporting and mime.hasUrls()
                and any(url.isLocalFile() for url in mime.urls())):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        if self.loading or self.exporting:
            event.ignore()
            return
        urls = event.mimeData().urls()
        for url in urls:
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix == ".ptproj":
                self.open_project(path)
                event.acceptProposedAction()
                return
            if suffix == ".ptpack":
                self.open_project_pack(path)
                event.acceptProposedAction()
                return
        new_paths = self.collect_drop_paths(urls)
        if not new_paths:
            self.set_status("Новых подходящих фотографий не найдено")
            event.acceptProposedAction()
            return
        logger.info("Добавление перетаскиванием: файлов: %s", len(new_paths))
        self.start_loading(new_paths)
        event.acceptProposedAction()

    def start_loading(self, new_paths, states=None):
        """Создаёт записи в списке и грузит миниатюры в фоновых потоках."""
        self._clear_undo_history()
        self._loading_failed = 0
        if states:
            self.pending_state.update(states)

        for path in new_paths:
            item = Item(path)
            item.layout = list(default_layout(self.style_for(item)))
            self.items[path] = item
            self.order.append(path)
            entry = QListWidgetItem(path.name)
            entry.setSizeHint(QSize(0, 72))
            self.list.addItem(entry)

        self.loading = True
        self.update_interaction_state()
        self.progress.set_value(0, animate=False)
        self.set_status(f"Найдено файлов: {len(new_paths)}")

        def run():
            workers = max(2, min(8, os.cpu_count() or 4))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(load_payload, p): p for p in new_paths}
                for done, future in enumerate(as_completed(futures), 1):
                    path = futures[future]
                    try:
                        payload = future.result()
                    except Exception as error:
                        logger.exception("ОШИБКА ЗАГРУЗКИ | %s", path)
                        payload = {"error": str(error)}
                    self.bus.loaded.emit(path, payload, done, len(new_paths))
            self.bus.load_done.emit(len(new_paths))

        threading.Thread(target=run, daemon=True, name="loader").start()

    def on_loaded(self, path, payload, done, total):
        item = self.items.get(path)
        if item is None:
            return
        row = self.order.index(path)
        entry = self.list.item(row)

        if not isinstance(payload, dict) or "src" not in payload:
            item.failed = True
            error = (payload.get("error") if isinstance(payload, dict) else None)
            item.error = error or "не удалось прочитать файл"
            self._loading_failed += 1
            short = item.error if len(item.error) <= 70 else item.error[:67] + "…"
            entry.setText(f"{path.name} — ошибка: {short}")
            entry.setToolTip(item.error)
        else:
            item.failed = False
            item.error = ""
            item.src = payload["src"]
            item.back = payload["back"]
            item.auto = payload["auto"]
            item.orientation = self.orient_mode or (
                "landscape" if payload["landscape"] else "portrait")
            item.layout = list(default_layout(self.style_for(item)))
            thumb = payload["thumb"]

            state = self.pending_state.pop(path, None)
            if state:
                turns = int(state.get("rot", 0)) % 4
                if turns:
                    item.src = rotate_qimage(item.src, turns)
                    if item.back is not None:
                        item.back = rotate_qimage(item.back, turns)
                    item.auto = (0, 0)
                    item.rot = turns
                    thumb = center_square(item.src)
                if state.get("orientation") in ("portrait", "landscape"):
                    item.orientation = state["orientation"]
                item.h = int(state.get("h", 0))
                item.v = int(state.get("v", 0))
                item.zoom = int(state.get("zoom", 100))
                item.caption = str(state.get("caption", ""))
                layout = state.get("layout")
                if isinstance(layout, list) and len(layout) == 3:
                    item.layout = [float(x) for x in layout]
                item.favorite = bool(state.get("favorite", False))
                item.adjust = normalize_adjust(state.get("adjust"))

            entry.setIcon(QIcon(rounded_pixmap(thumb, THUMB_PX, 22)))
            entry.setText(("★ " if item.favorite else "") + path.name)
            if self.cur is None:
                self.list.setCurrentRow(row)

        self.progress.set_value(done * 100 / total)
        self.set_status(f"Загрузка {done} / {total}: {path.name}")

    def on_load_done(self, total):
        self.loading = False
        self.progress.set_value(100)
        failed = self._loading_failed
        text = f"Готово: {max(0, total - failed)} фото добавлено"
        if failed:
            text += f" · ошибок загрузки: {failed} — подробности в списке и логе"
        if self.project_missing:
            text += f" · не найдено файлов: {self.project_missing}"
            self.project_missing = 0
        self.set_status(text)
        QTimer.singleShot(900, lambda: self.progress.set_value(0))
        if self.pending_current in self.items:
            self.list.setCurrentRow(self.order.index(self.pending_current))
        self.pending_current = None
        self.update_interaction_state()
        self._schedule_autosave()

    def clear_files(self):
        if self.loading or self.exporting:
            return
        self._clear_undo_history()
        self.items.clear()
        self.order.clear()
        self.cur = None
        self.watermark_text = ""
        self.watermark_position = "br"
        self.watermark_opacity = WATERMARK_OPACITY_DEFAULT
        self.preview.watermark_text = ""
        self.preview.watermark_position = "br"
        self.preview.watermark_opacity = WATERMARK_OPACITY_DEFAULT
        self.list.clear()
        self.preview.item = None
        self.preview.update()
        self.backdrop.set_image(None)
        self.intro_pending = True
        self.set_status("Добавьте фотографии")
        self.update_format_label()
        self.update_interaction_state()
        self._delete_autosave()

    # ---------- экспорт ----------

    def collect_jobs(self, only_current=False):
        """Задачи для печати: те же карточки, что уходят в PDF."""
        if only_current:
            ready = ([self.cur] if self.cur is not None
                     and self.cur.src is not None else [])
        else:
            ready = [self.items[p] for p in self.order
                     if self.items[p].src is not None]
        effect = self.effect_job()
        return [{"path": it.path, "style": self.style_for(it),
                 "settings": (it.h, it.v, it.zoom), "caption": it.caption,
                 "layout": tuple(it.layout), "rot": it.rot,
                 "effect": effect, "adjust": dict(it.adjust),
                 "watermark": self.watermark_text,
                 "watermark_position": self.watermark_position,
                 "watermark_opacity": self.watermark_opacity,
                 "to_srgb": True}
                for it in ready]

    def open_print(self):
        if self.loading or self.exporting:
            return
        if not self.collect_jobs():
            msg_information(self, "Печать",
                                    "Сначала добавьте фотографии.")
            return
        try:
            dialog = PrintDialog(self, self.collect_jobs, self.font_path,
                                 self.cur is not None)
        except Exception:
            logger.exception("Не удалось открыть окно печати")
            self.set_status("Не удалось открыть окно печати, см. лог")
            return
        dialog.exec()

    def start_export(self, only_current=False):
        if self.loading or self.exporting:
            return
        if only_current:
            ready = ([self.cur] if self.cur is not None
                     and self.cur.src is not None else [])
        else:
            ready = [self.items[p] for p in self.order
                     if self.items[p].src is not None]
        if not ready:
            msg_information(self, "Экспорт",
                                    "Сначала добавьте фотографии.")
            return

        target, _ = QFileDialog.getSaveFileName(
            self, "Сохранить PDF",
            f"{ready[0].path.stem}.pdf" if only_current else "polaroid_cards.pdf",
            "PDF (*.pdf)")
        if not target:
            return
        if not target.lower().endswith(".pdf"):
            target += ".pdf"

        effect = self.effect_job()
        jobs = [{"path": it.path, "style": self.style_for(it),
                 "settings": (it.h, it.v, it.zoom), "caption": it.caption,
                 "layout": tuple(it.layout), "rot": it.rot,
                 "effect": effect, "to_srgb": True}
                for it in ready]
        font_path = self.font_path

        self.exporting = True
        self._close_when_idle = False
        self.cancel_event.clear()
        self.cancel_button.show()
        self.update_interaction_state()
        self.progress.set_value(0, animate=False)
        self.set_status("Подготовка экспорта...")

        def run():
            try:
                result = export_pdf(
                    jobs, font_path, target, self.cancel_event,
                    lambda d, t: self.bus.export_progress.emit(d, t))
                self.bus.export_done.emit(
                    target, result["pages"], result["size_mb"],
                    result["failed"])
            except InterruptedError:
                self.bus.export_cancelled.emit()
            except Exception as error:
                logger.exception("Ошибка экспорта")
                self.bus.export_error.emit(
                    f"Не удалось создать PDF: {error}")

        threading.Thread(target=run, daemon=True, name="export").start()

    def finish_export_ui(self):
        self.exporting = False
        self.cancel_button.hide()
        self.update_interaction_state()
        QTimer.singleShot(900, lambda: self.progress.set_value(0))
        if getattr(self, "_close_when_idle", False):
            self._close_when_idle = False
            QTimer.singleShot(0, self.close)

    def on_export_progress(self, done, total):
        self.progress.set_value(done * 100 / total)
        self.set_status(f"Экспорт: {done} / {total}")

    def on_export_done(self, path, count, size, failed=None):
        closing = getattr(self, "_close_when_idle", False)
        self.finish_export_ui()
        failed = failed or []
        suffix = f" · пропущено: {len(failed)}" if failed else ""
        self.set_status(f"PDF сохранён: {path}{suffix}")
        if closing:
            logger.info("Экспорт завершён при закрытии: %s", path)
            return
        if failed:
            details = "\n".join(
                f"• {Path(item['path']).name}: {item['error']}"
                for item in failed[:5])
            if len(failed) > 5:
                details += f"\n… и ещё {len(failed) - 5}"
            msg_warning(
                self, "Готово с замечаниями",
                f"PDF сохранён:\n{path}\n\nСтраниц: {count}\n"
                f"Размер: {size:.1f} МБ\n\n"
                f"Пропущено карточек: {len(failed)}\n{details}")
            return
        msg_information(
            self, "Готово",
            f"PDF сохранён:\n{path}\n\nСтраниц: {count}\n"
            f"Размер: {size:.1f} МБ")

    def on_export_error(self, message):
        closing = getattr(self, "_close_when_idle", False)
        self.finish_export_ui()
        self.set_status("Ошибка экспорта")
        if not closing:
            msg_critical(self, "Ошибка экспорта", message)

    def on_export_cancelled(self):
        self.finish_export_ui()
        self.set_status("Экспорт отменён")

    # ---------- расширенные возможности ----------

    def _current_job(self):
        jobs = self.collect_jobs(True)
        return jobs[0] if jobs else None

    def export_current_image(self):
        job = self._current_job()
        if job is None:
            msg_information(self, "Экспорт",
                                    "Сначала выберите фотографию.")
            return
        dpi = ask_export_dpi(self, "Экспорт карточки в изображение")
        if dpi is None:
            return
        job["ppmm"] = dpi / 25.4
        target, _ = QFileDialog.getSaveFileName(
            self, "Экспорт карточки в изображение",
            f"{job['path'].stem}.jpg",
            "JPEG (*.jpg *.jpeg);;PNG (*.png);;WebP (*.webp)")
        if not target:
            return
        ext = Path(target).suffix.lower()
        fmt = ext.lstrip(".")
        if fmt == "jpeg":
            fmt = "jpg"
        if fmt not in EXPORT_FORMATS:
            fmt = "jpg"
            target += ".jpg"
        try:
            saved = render_card_to_path(job, self.font_path, target, fmt, 100)
        except Exception as error:
            logger.exception("Не удалось сохранить изображение")
            msg_critical(self, "Экспорт",
                                 f"Не удалось сохранить изображение: {error}")
            return
        self.set_status(f"Карточка сохранена: {saved}")
        msg_information(self, "Готово",
                                f"Карточка сохранена:\n{saved}")

    def copy_current_card(self):
        job = self._current_job()
        if job is None:
            msg_information(self, "Буфер обмена",
                                    "Сначала выберите фотографию.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            card = render_card_image(dict(job, to_srgb=True), self.font_path)
            QApplication.clipboard().setImage(pil_to_qimage(card))
        except Exception as error:
            logger.exception("Не удалось скопировать карточку")
            msg_critical(self, "Буфер обмена",
                                 f"Не удалось скопировать карточку: {error}")
        else:
            self.set_status("Карточка скопирована в буфер обмена")
        finally:
            QApplication.restoreOverrideCursor()

    def apply_caption_template_dialog(self):
        if not self.items or self.cur is None:
            msg_information(self, "Подписи по шаблону",
                                    "Сначала добавьте фотографии.")
            return
        template, ok = dlg_get_text(
            self, "Подписи по шаблону",
            "Доступно: {index}, {total}, {filename}, {stem}, {date},\n"
            "{exif_date}. Например: {exif_date} · {index:02d}/{total}",
            text="{index:02d} / {total}")
        if not ok:
            return
        self.apply_caption_template(template)

    def apply_caption_template(self, template):
        ready = [self.items[p] for p in self.order
                 if self.items[p].src is not None]
        if not ready:
            msg_information(self, "Подписи по шаблону",
                                    "Сначала добавьте фотографии.")
            return False
        self._remember_undo()
        today = datetime.date.today()
        captions = []
        try:
            for index, item in enumerate(ready, 1):
                exif = exif_date_text(item.path) if "{exif_date" in template else ""
                captions.append(expand_template(
                    template, index, len(ready), item.path,
                    today=today, exif_date=exif))
        except Exception as error:
            msg_critical(self, "Подписи по шаблону",
                                 f"Ошибка в шаблоне: {error}")
            return False
        for item, caption in zip(ready, captions):
            item.caption = caption
        if self.cur is not None:
            self.caption_edit.blockSignals(True)
            self.caption_edit.setText(self.cur.caption)
            self.caption_edit.blockSignals(False)
            self.preview.update()
        self.set_status(f"Подписи применены к {len(ready)} фото")
        self._schedule_autosave()
        return True

    def toggle_favorite(self):
        item = self.cur
        if item is None or item.src is None:
            return
        item.favorite = not item.favorite
        row = self.order.index(item.path)
        entry = self.list.item(row)
        if entry is not None:
            entry.setText(("★ " if item.favorite else "") + item.path.name)
        self.set_status(
            ("Добавлено в избранное: " if item.favorite
             else "Убрано из избранного: ") + item.path.name)
        self._schedule_autosave()

    def set_favorites_only(self, enabled):
        self._favorites_only = bool(enabled)
        for row, path in enumerate(self.order):
            entry = self.list.item(row)
            item = self.items.get(path)
            if entry is not None and item is not None:
                entry.setHidden(self._favorites_only and not item.favorite)
        count = sum(1 for item in self.items.values()
                    if item.src is not None and item.favorite)
        self.set_status(
            f"Показаны только избранные: {count}" if self._favorites_only
            else "Показаны все фотографии")

    def show_photo_info(self):
        item = self.cur
        if item is None or item.src is None:
            msg_information(self, "Информация о фото",
                                    "Сначала выберите фотографию.")
            return
        exif = exif_info(item.path)
        try:
            with Image.open(item.path) as image:
                size = f"{image.width} × {image.height}"
                icc = "есть" if image.info.get("icc_profile") else "нет"
        except Exception:
            size, icc = "?", "?"
        text = (f"Файл: {item.path.name}\nПуть: {item.path}\n"
                f"Размер: {size}\nICC-профиль: {icc}\n"
                f"Камера: {exif.get('camera', '') or '—'}\n"
                f"Модель: {exif.get('model', '') or '—'}\n"
                f"Дата съёмки: {exif.get('date', '') or '—'}\n"
                f"Поворот: {item.rot * 90}°")
        msg_information(self, "Информация о фото", text)

    def find_photo_dialog(self):
        if not self.order:
            msg_information(self, "Поиск фото",
                                    "Список фотографий пуст.")
            return
        text, ok = dlg_get_text(self, "Поиск фото",
                                        "Часть имени файла:")
        if not ok or not text.strip():
            return
        needle = text.strip().lower()
        for row, path in enumerate(self.order):
            if needle in path.name.lower():
                self.list.setCurrentRow(row)
                self.set_status(f"Найдено: {path.name}")
                return
        self.set_status(f"Фото с «{text.strip()}» не найдено")

    def auto_center_face(self):
        item = self.cur
        if item is None or item.src is None:
            return
        try:
            image = rotate_pil(load_reduced(item.path, PREVIEW_SOURCE_SIZE),
                               item.rot)
            center = detect_face_center(image)
        except Exception:
            logger.exception("Ошибка поиска лица")
            center = None
        self._remember_undo()
        if center is None:
            item.h, item.v = item.auto
            item.zoom = 100
            self.set_status(
                "Лицо не найдено — применено центрирование по объекту")
        else:
            item.h, item.v = center
            item.zoom = 100
            self.set_status("Кадрирование центрировано по лицу")
        self.sync_sliders(animate=True)
        self.preview.set_crop(item.h, item.v, 100)

    def _preset_from_current(self, name):
        effect_id = self.effect_id if self.effect_id in EFFECTS else None
        return {
            "name": name,
            "style": self.style_spec(),
            "effect_id": effect_id,
            "effect_params": (effect_params(effect_id)
                              if effect_id else None),
            "layout": (list(self.cur.layout) if self.cur is not None
                       else list(default_layout(self.style_obj))),
            "font": self.font_combo.currentText(),
        }

    def save_style_preset_dialog(self):
        name, ok = dlg_get_text(self, "Сохранить пресет",
                                        "Название пресета:")
        if not ok or not name.strip():
            return
        name = name.strip()
        builtin_names = {p["name"] for p in BUILTIN_STYLE_PRESETS}
        if name in builtin_names:
            msg_information(self, "Пресет",
                                    "Это имя занято встроенным пресетом.")
            return
        presets = load_style_presets()
        presets[name] = self._preset_from_current(name)
        try:
            save_style_presets(presets)
        except Exception as error:
            msg_critical(self, "Пресет",
                                 f"Не удалось сохранить пресет: {error}")
            return
        self.set_status(f"Пресет сохранён: {name}")

    def apply_style_preset(self, name):
        presets = load_style_presets()
        preset = presets.get(name)
        if preset is None:
            return False
        self._remember_undo()
        try:
            if isinstance(preset.get("style"), dict):
                self.restore_style(preset["style"])
            effect_id = preset.get("effect_id")
            if effect_id in EFFECTS:
                saved = preset.get("effect_params") or {}
                SETTINGS["fx_params"][effect_id] = {
                    k: int(max(lo, min(hi, int(saved.get(k, default)))))
                    for k, _, lo, hi, default in FX_KEYS
                    if isinstance(saved.get(k, default), (int, float))}
            self._select_effect_with_undo(
                effect_id if effect_id in EFFECTS else None)
            font = preset.get("font")
            if font in self.fonts:
                self.font_combo.setCurrentText(font)
                self.font_path = self.fonts[font]
                self.preview.font_path = self.font_path
                SETTINGS["font"] = font
            layout = preset.get("layout")
            if isinstance(layout, (list, tuple)) and len(layout) == 3:
                for item in self.items.values():
                    item.layout = [float(x) for x in layout]
            if self.cur is not None:
                self.preview.set_style(self.style_for(self.cur), animate=True)
                self.sync_sliders(animate=True)
                self.preview.update()
            self.refresh_effect_thumbs()
            save_settings()
            self._schedule_autosave()
            self.set_status(f"Применён пресет: {name}")
            return True
        except Exception as error:
            logger.exception("Ошибка применения пресета")
            msg_critical(self, "Пресет",
                                 f"Не удалось применить пресет: {error}")
            return False

    def apply_style_preset_dialog(self):
        names = list(load_style_presets())
        if not names:
            return
        name, ok = dlg_get_item(self, "Применить пресет",
                                        "Пресет оформления:", names, 0, False)
        if ok:
            self.apply_style_preset(name)

    def export_style_presets_dialog(self):
        target, _ = QFileDialog.getSaveFileName(
            self, "Экспорт пресетов", "polaroid_presets.ptpreset",
            PRESET_FILTER)
        if not target:
            return
        if not target.lower().endswith(".ptpreset"):
            target += ".ptpreset"
        try:
            write_text_atomic(target, json.dumps(
                list(load_style_presets().values()),
                ensure_ascii=False, indent=2))
        except Exception as error:
            msg_critical(self, "Пресеты",
                                 f"Не удалось экспортировать: {error}")
            return
        self.set_status(f"Пресеты сохранены: {Path(target).name}")

    def import_style_presets_dialog(self):
        source, _ = QFileDialog.getOpenFileName(
            self, "Импорт пресетов", "", PRESET_FILTER + ";;JSON (*.json)")
        if not source:
            return
        try:
            data = json.loads(Path(source).read_text(encoding="utf-8"))
        except Exception as error:
            msg_critical(self, "Пресеты",
                                 f"Не удалось прочитать файл: {error}")
            return
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            msg_warning(self, "Пресеты", "Файл не содержит пресетов.")
            return
        presets = load_style_presets()
        builtin_names = {p["name"] for p in BUILTIN_STYLE_PRESETS}
        added = 0
        for raw in data:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name", "")).strip()
            if not name or name in builtin_names:
                continue
            raw["name"] = name
            presets[name] = raw
            added += 1
        try:
            save_style_presets(presets)
        except Exception as error:
            msg_critical(self, "Пресеты",
                                 f"Не удалось сохранить пресеты: {error}")
            return
        self.set_status(f"Импортировано пресетов: {added}")

    def _begin_batch(self):
        if self.loading or self.exporting:
            return None
        jobs = self.collect_jobs()
        if not jobs:
            msg_information(self, "Экспорт",
                                    "Сначала добавьте фотографии.")
            return None
        self.exporting = True
        self._close_when_idle = False
        self.cancel_event.clear()
        self.cancel_button.show()
        self.update_interaction_state()
        self.progress.set_value(0, animate=False)
        return jobs

    def _ask_image_batch(self, zip_mode=False):
        if self.loading or self.exporting:
            return
        if not self.collect_jobs():
            msg_information(self, "Экспорт",
                                    "Сначала добавьте фотографии.")
            return
        title = "Экспорт изображений в ZIP" if zip_mode else "Пакетный экспорт"
        fmt_title, ok = dlg_get_item(
            self, title, "Формат изображений:", ["JPG", "PNG", "WebP"],
            0, False)
        if not ok:
            return
        fmt = fmt_title.lower()
        template, ok = dlg_get_text(
            self, title, "Шаблон имени файла ({index}, {stem}, {date}):",
            text="{index:02d}_{stem}")
        if not ok:
            return
        quality = 100
        if fmt in ("jpg", "webp"):
            quality, ok = dlg_get_int(
                self, title,
                "Качество JPG/WebP (60–100, меньше — легче файл):",
                100, 60, 100, 1)
            if not ok:
                return
        dpi = ask_export_dpi(self, title)
        if dpi is None:
            return
        if zip_mode:
            target, _ = QFileDialog.getSaveFileName(
                self, title, "polaroid_cards.zip", "ZIP (*.zip)")
            if not target:
                return
            if not target.lower().endswith(".zip"):
                target += ".zip"
        else:
            target = QFileDialog.getExistingDirectory(
                self, "Куда сохранить изображения")
            if not target:
                return
        jobs = self._begin_batch()
        if jobs is None:
            return
        for job in jobs:
            job["ppmm"] = dpi / 25.4
        self.cancel_button.show()
        self.update_interaction_state()
        self.set_status("Подготовка экспорта изображений...")

        def run():
            try:
                progress = lambda d, t: self.bus.batch_progress.emit(d, t)
                if zip_mode:
                    result = export_images_zip(
                        jobs, self.font_path, target, fmt, template,
                        quality=quality, cancel_event=self.cancel_event,
                        on_progress=progress)
                    count = len(result["files"])
                    failed = result["failed"]
                    done_target = result["zip"]
                else:
                    result = export_image_batch(
                        jobs, self.font_path, target, fmt, template,
                        quality=quality, cancel_event=self.cancel_event,
                        on_progress=progress)
                    count = len(result["written"])
                    failed = result["failed"]
                    done_target = target
                self.bus.batch_done.emit(done_target, count, failed)
            except InterruptedError:
                self.bus.export_cancelled.emit()
            except Exception as error:
                logger.exception("Ошибка пакетного экспорта")
                self.bus.batch_error.emit(str(error))

        threading.Thread(target=run, daemon=True, name="image-export").start()

    def export_images_dialog(self):
        self._ask_image_batch(False)

    def export_zip_dialog(self):
        self._ask_image_batch(True)

    def on_batch_progress(self, done, total):
        self.progress.set_value(done * 100 / max(1, total))
        self.set_status(f"Экспорт: {done} / {total}")

    def on_batch_done(self, target, count, failed=None):
        closing = getattr(self, "_close_when_idle", False)
        self.finish_export_ui()
        failed = failed or []
        suffix = f" · пропущено: {len(failed)}" if failed else ""
        self.set_status(f"Готово: {target}{suffix}")
        if closing:
            return
        if failed:
            details = "\n".join(
                f"• {Path(item['path']).name}: {item['error']}"
                for item in failed[:5])
            msg_warning(
                self, "Готово с замечаниями",
                f"Сохранено файлов: {count}\n{target}\n\n"
                f"Пропущено: {len(failed)}\n{details}")
            return
        msg_information(
            self, "Готово", f"Сохранено файлов: {count}\n{target}")

    def on_batch_error(self, message):
        closing = getattr(self, "_close_when_idle", False)
        self.finish_export_ui()
        self.set_status("Ошибка экспорта")
        if not closing:
            msg_critical(self, "Ошибка экспорта", message)

    def export_sheet_dialog(self):
        jobs = self.collect_jobs()
        if not jobs:
            msg_information(self, "Печатный лист",
                                    "Сначала добавьте фотографии.")
            return
        papers = list(SHEET_PAPERS)
        paper, ok = dlg_get_item(
            self, "Печатный лист", "Бумага:", papers, papers.index("A4"),
            False)
        if not ok:
            return
        fmt_title, ok = dlg_get_item(
            self, "Печатный лист", "Формат файла:",
            ["PDF", "PNG", "JPG", "WebP"], 0, False)
        if not ok:
            return
        copies, ok = dlg_get_int(
            self, "Печатный лист", "Копий каждой карточки:", 1, 1, 100, 1)
        if not ok:
            return
        gap, ok = dlg_get_double(
            self, "Печатный лист", "Зазор между карточками, мм:",
            2.0, 0.0, 30.0, 1)
        if not ok:
            return
        margin, ok = dlg_get_double(
            self, "Печатный лист", "Поля листа, мм:", 5.0, 0.0, 30.0, 1)
        if not ok:
            return
        answer = msg_question(
            self, "Печатный лист", "Добавить метки реза?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        marks = answer == QMessageBox.StandardButton.Yes
        fmt = fmt_title.lower()
        ext = ".pdf" if fmt == "pdf" else "." + fmt
        target, _ = QFileDialog.getSaveFileName(
            self, "Экспорт печатного листа",
            f"polaroid_{paper.lower()}{ext}",
            "PDF (*.pdf);;PNG (*.png);;JPEG (*.jpg);;WebP (*.webp)")
        if not target:
            return
        if not Path(target).suffix:
            target += ext
        actual_fmt = "pdf" if Path(target).suffix.lower() == ".pdf" else Path(target).suffix.lower().lstrip(".")
        if actual_fmt == "jpeg":
            actual_fmt = "jpg"
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if actual_fmt == "pdf":
                result = export_sheets(
                    jobs, self.font_path, target, "pdf", paper, copies,
                    gap, margin, marks, False, 300)
                message = (f"Печатный лист сохранён:\n{result['path']}\n"
                           f"Страниц: {result['pages']}")
            else:
                result = export_sheets(
                    jobs, self.font_path, target, actual_fmt, paper, copies,
                    gap, margin, marks, False, 300)
                message = "Сохранены листы:\n" + "\n".join(result["paths"])
        except Exception as error:
            logger.exception("Ошибка экспорта печатного листа")
            msg_critical(self, "Печатный лист",
                                 f"Не удалось создать лист: {error}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.set_status(f"Печатный лист сохранён: {target}")
        msg_information(self, "Готово", message)

    def save_project_pack(self):
        if not self.order:
            msg_information(self, "Проект одним файлом",
                                    "Сначала добавьте фотографии.")
            return
        target, _ = QFileDialog.getSaveFileName(
            self, "Сохранить проект одним файлом", "project.ptpack",
            PACK_FILTER)
        if not target:
            return
        if not target.lower().endswith(".ptpack"):
            target += ".ptpack"
        target = Path(target)
        data = self.project_data()
        temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED,
                                 compresslevel=6) as archive:
                for index, entry in enumerate(data["items"], 1):
                    source = Path(entry["path"])
                    arc = f"photos/{index:02d}_{sanitize_filename(source.name)}"
                    archive.write(source, arc)
                    entry["path"] = arc
                archive.writestr(
                    "project.ptproj", json.dumps(data, ensure_ascii=False,
                                                 indent=2))
                archive.writestr("manifest.json", json.dumps({
                    "app": "PolaroidTool", "kind": "ptpack", "version": 1,
                }, ensure_ascii=False, indent=2))
            os.replace(temp, target)
        except Exception as error:
            logger.exception("Не удалось сохранить .ptpack")
            try:
                temp.unlink()
            except OSError:
                pass
            msg_critical(self, "Проект одним файлом",
                                 f"Не удалось сохранить: {error}")
            return
        self._remember_recent_project(target)
        self.set_status(f"Проект одним файлом сохранён: {target.name}")
        msg_information(self, "Готово",
                                f"Проект сохранён одним файлом:\n{target}")

    def open_project_pack(self, path=None, remember=True):
        if self.loading or self.exporting:
            return
        chosen = str(path) if path else ""
        if not chosen:
            chosen, _ = QFileDialog.getOpenFileName(
                self, "Открыть проект одним файлом", "", PACK_FILTER)
        if not chosen:
            return
        pack = Path(chosen)
        cache_root = SCRIPT_DIR / ".project_cache"
        safe_name = sanitize_filename(pack.stem, "pack")
        digest = hashlib.sha1(str(pack.resolve()).encode("utf-8")).hexdigest()[:8]
        dest = cache_root / f"{safe_name}_{digest}"
        try:
            cache_root.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(pack, "r") as archive:
                names = archive.namelist()
                if "project.ptproj" not in names:
                    raise ValueError("В архиве нет project.ptproj")
                for member in names:
                    if member.endswith("/") or member == "manifest.json":
                        continue
                    rel = Path(member)
                    if rel.is_absolute() or ".." in rel.parts:
                        raise ValueError("Недопустимый путь в архиве")
                    out = (dest / rel).resolve()
                    if dest.resolve() not in out.parents and out != dest.resolve():
                        raise ValueError("Недопустимый путь в архиве")
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as src, open(out, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            mapped = json.loads((dest / "project.ptproj").read_text(
                encoding="utf-8"))
            for entry in mapped.get("items", []):
                raw = str(entry.get("path", ""))
                if raw:
                    entry["path"] = str((dest / raw).resolve())
            mapped_path = dest / "project_mapped.ptproj"
            write_text_atomic(mapped_path, json.dumps(
                mapped, ensure_ascii=False, indent=2))
        except Exception as error:
            logger.exception("Не удалось открыть .ptpack")
            msg_critical(self, "Проект одним файлом",
                                 f"Не удалось открыть: {error}")
            return
        self.open_project(mapped_path, remember=False)
        if remember:
            self._remember_recent_project(pack)
        self.project_path = None
        self.setWindowTitle(f"Polaroid Tool — {pack.name}")

    def open_recent(self, path):
        p = Path(path)
        if p.suffix.lower() == ".ptpack":
            self.open_project_pack(p)
        else:
            self.open_project(p)

    def show_diagnostics(self):
        lines = [f"Polaroid Tool {APP_VERSION}",
                 f"Python {platform.python_version()} ({platform.platform()})"]
        for label_text, loader in (
                ("PySide6", lambda: __import__("PySide6").__version__),
                ("Pillow", lambda: __import__("PIL").__version__),
                ("reportlab", lambda: __import__("reportlab").Version),
                ("pillow-heif", lambda: pillow_heif.__version__
                 if pillow_heif else "нет")):
            try:
                lines.append(f"{label_text}: {loader()}")
            except Exception:
                lines.append(f"{label_text}: ?")
        lines += [
            f"Шрифтов: {len(self.fonts)} · выбран: {self.font_combo.currentText()}",
            f"ICC-профилей: {len(list_icc_profiles())}",
            "Принтеры: " + (", ".join(i.printerName()
                                     for i in QPrinterInfo.availablePrinters())
                             or "нет"),
            f"Экран: {FrameClock.instance().screen_rate():.1f} Гц",
            f"Кадры: {FrameClock.instance().source_label()}",
            f"Папка программы: {SCRIPT_DIR}",
        ]
        text = "\n".join(lines)
        QApplication.clipboard().setText(text)
        msg_information(self, "Диагностика",
                                text + "\n\n(скопировано в буфер обмена)")

    def export_test_sheet_dialog(self):
        target_path = RESOURCE_DIR / "print_test" / "test_target_srgb.jpg"
        if not target_path.exists():
            msg_warning(self, "Тестовый лист",
                                "Не найден print_test/test_target_srgb.jpg")
            return
        style = STYLES[0]
        job = {"path": target_path, "style": style, "settings": (0, 0, 100),
               "caption": "", "layout": list(default_layout(style)),
               "rot": 0, "effect": None, "to_srgb": True}
        target, _ = QFileDialog.getSaveFileName(
            self, "Тестовый печатный лист", "polaroid_test_A4.pdf",
            "PDF (*.pdf);;PNG (*.png);;JPEG (*.jpg)")
        if not target:
            return
        fmt = "pdf" if Path(target).suffix.lower() == ".pdf" else Path(target).suffix.lower().lstrip(".")
        if fmt == "jpeg":
            fmt = "jpg"
        if fmt not in ("pdf", "png", "jpg"):
            fmt = "pdf"
            target += ".pdf"
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if fmt == "pdf":
                result = export_sheets([job], self.font_path, target, "pdf",
                                       "A4", 4, 2.0, 5.0, True, False, 300)
                text = f"Тестовый лист сохранён:\n{result['path']}"
            else:
                result = export_sheets([job], self.font_path, target, fmt,
                                       "A4", 4, 2.0, 5.0, True, False, 300)
                text = "Тестовые листы:\n" + "\n".join(result["paths"])
        except Exception as error:
            msg_critical(self, "Тестовый лист",
                                 f"Не удалось создать тестовый лист: {error}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        msg_information(self, "Готово", text)


# ============================================================
# ЗАПУСК
# ============================================================

def _ui_family_has_cyrillic(family):
    try:
        return (QFontDatabase.WritingSystem.Cyrillic
                in QFontDatabase.writingSystems(family))
    except Exception:
        return False


def load_ui_font():
    if FONTS_DIR.is_dir():
        for path in FONTS_DIR.iterdir():
            if path.suffix.lower() in (".ttf", ".otf"):
                QFontDatabase.addApplicationFont(str(path))

    families = set(QFontDatabase.families())
    preferred = ("Google Sans", "Google Sans Flex", "SF Pro Display",
                 "Segoe UI Variable Text", "Segoe UI", "Helvetica Neue",
                 "DejaVu Sans")
    for name in preferred:
        if name in families and _ui_family_has_cyrillic(name):
            return name
    suitable = sorted((name for name in families
                       if _ui_family_has_cyrillic(name)),
                      key=lambda name: (len(name), name.lower()))
    if suitable:
        return suitable[0]
    for name in preferred:
        if name in families:
            return name
    return QApplication.font().family()


def cli_collect_inputs(inputs, recursive=True):
    files, seen = [], set()
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            iterator = path.rglob("*") if recursive else path.iterdir()
            for file in iterator:
                if (file.is_file() and file.suffix.lower() in SUPPORTED
                        and file not in seen):
                    seen.add(file)
                    files.append(file)
        elif (path.is_file() and path.suffix.lower() in SUPPORTED
              and path not in seen):
            seen.add(path)
            files.append(path)
    return sorted(files)


def cli_find_style(name):
    candidates = list(STYLES) + load_saved_styles()
    if str(name).isdigit():
        index = int(name)
        if 0 <= index < len(STYLES):
            return STYLES[index]
    lowered = str(name).strip().lower()
    for style in candidates:
        if lowered in (style.name.lower(), style.label.lower()):
            return style
    return None


def cli_diagnostics_text():
    import PIL
    import PySide6
    import reportlab
    lines = [f"Polaroid Tool {APP_VERSION}",
             f"Python {platform.python_version()} · {platform.platform()}",
             f"PySide6 {PySide6.__version__} · Pillow {PIL.__version__} · "
             f"reportlab {reportlab.Version}",
             f"HEIC: {'да' if HEIF_SUPPORTED else 'нет'} · "
             f"OpenCV: {'да' if _face_cascade() else 'нет'}",
             f"Экран: {FrameClock.instance().screen_rate():.1f} Гц · "
             f"{FrameClock.instance().source_label()}",
             f"Стилей: {len(STYLES)} · ICC: {len(list_icc_profiles())}",
             "Принтеры: " + (", ".join(
                 p.printerName() for p in QPrinterInfo.availablePrinters())
                 or "нет")]
    return "\n".join(lines)


def cli_main(argv=None):
    parser = argparse.ArgumentParser(
        prog="PolaroidTool.py --cli",
        description="Polaroid Tool CLI: пакетный экспорт без GUI.")
    parser.add_argument("--cli", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--input", "-i", nargs="+", help="Фото или папки")
    parser.add_argument("--output", "-o", help="Папка результатов")
    parser.add_argument("--formats", default="pdf",
                        help="pdf,jpg,png,webp,zip (через запятую)")
    parser.add_argument("--style", default="Polaroid 600 / i-Type")
    parser.add_argument("--effect", default="none")
    parser.add_argument("--font", default=None,
                        help="Имя системного шрифта или путь к TTF")
    parser.add_argument("--caption", default="",
                        help="Шаблон: {index} {total} {date} {exif_date} {stem}")
    parser.add_argument("--watermark", default="",
                        help="Подпись автора (водяной знак) на каждой карточке")
    parser.add_argument("--watermark-position", default="br",
                        choices=list(WATERMARK_POSITION_CODES),
                        help="Положение: br, bc, bl, tr, tc, tl или center")
    parser.add_argument("--watermark-opacity", type=int, default=53,
                        help="Заметность водяного знака, 25–100 %%")
    parser.add_argument("--dpi", type=int, default=300,
                        choices=list(EXPORT_DPI_CHOICES),
                        help="Разрешение карточек: 150, 300 или 600 DPI")
    parser.add_argument("--name-template", default="{index:02d}_{stem}")
    parser.add_argument("--quality", type=int, default=100)
    parser.add_argument("--no-recursive", action="store_true")
    parser.add_argument("--sheet", default=None,
                        choices=list(SHEET_PAPERS),
                        help="Дополнительно экспортировать печатные листы")
    parser.add_argument("--sheet-format", default="pdf",
                        choices=["pdf", "png", "jpg", "webp"])
    parser.add_argument("--sheet-copies", type=int, default=1)
    parser.add_argument("--list-styles", action="store_true")
    parser.add_argument("--list-presets", action="store_true")
    parser.add_argument("--diagnose", action="store_true")
    parser.add_argument("--version", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if args.version:
        print(APP_VERSION)
        return 0
    if args.list_styles:
        for index, style in enumerate(STYLES):
            print(f"{index:2d}  {style.label}")
        return 0
    if args.list_presets:
        for name in load_style_presets():
            print(name)
        return 0
    if args.diagnose:
        print(cli_diagnostics_text())
        return 0
    if not args.input or not args.output:
        parser.error("нужны --input и --output")

    load_settings()
    files = cli_collect_inputs(args.input, not args.no_recursive)
    if not files:
        print(json.dumps({"error": "Не найдено поддерживаемых фотографий",
                          "files": 0}, ensure_ascii=False))
        return 2
    style = cli_find_style(args.style)
    if style is None:
        parser.error(f"неизвестный стиль: {args.style}; "
                     "см. --list-styles")
    effect_name = (args.effect or "none").lower()
    if effect_name in ("none", "нет", "off", ""):
        effect_id = None
    elif effect_name in EFFECTS:
        effect_id = effect_name
    else:
        parser.error(f"неизвестный эффект: {args.effect}")
    font_path = args.font
    if font_path and not Path(font_path).is_file():
        fonts = discover_fonts()
        if font_path in fonts:
            font_path = fonts[font_path]
        else:
            matches = [p for n, p in fonts.items()
                       if font_path.lower() in n.lower()]
            if not matches:
                parser.error(f"шрифт не найден: {args.font}")
            font_path = matches[0]
    if not font_path:
        fonts = discover_fonts()
        if fonts:
            font_path = fonts[pick_default_font(fonts)]
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    jobs, failed_build = [], []
    effect = ({"params": effect_params(effect_id),
               "tone": EFFECTS[effect_id]["tone"]} if effect_id else None)
    for index, path in enumerate(files, 1):
        try:
            reduced = load_reduced(path, PREVIEW_SOURCE_SIZE)
            oriented = style.oriented(reduced.width > reduced.height)
            caption = expand_template(
                args.caption, index, len(files), path,
                exif_date=(exif_date_text(path)
                           if "{exif_date" in args.caption else ""))
            jobs.append({
                "path": path, "style": oriented, "settings": (0, 0, 100),
                "caption": caption, "layout": list(default_layout(oriented)),
                "rot": 0, "effect": effect,
                "watermark": args.watermark.strip()[:80],
                "watermark_position": args.watermark_position,
                "watermark_opacity": args.watermark_opacity,
                "ppmm": args.dpi / 25.4, "to_srgb": True,
            })
        except Exception as error:
            failed_build.append({"path": str(path), "error": str(error)})
    result = {"app": "Polaroid Tool", "version": APP_VERSION,
              "input_files": len(files), "jobs": len(jobs),
              "outputs": [], "failed": failed_build, "ok": True}
    formats = [f.strip().lower() for f in args.formats.split(",") if f.strip()]
    progress = (lambda done, total: None if args.quiet else print(
        f"\r{done}/{total}", end="", flush=True, file=sys.stderr))
    try:
        for fmt in formats:
            if fmt == "pdf":
                target = out_dir / "cards.pdf"
                r = export_pdf(jobs, font_path, target,
                               threading.Event(), progress)
                if not args.quiet:
                    print(file=sys.stderr)
                result["outputs"].append({"format": "pdf", "path": str(target),
                                          "pages": r["pages"]})
                result["failed"].extend(r["failed"])
            elif fmt in ("jpg", "png", "webp"):
                r = export_image_batch(
                    jobs, font_path, out_dir, fmt, args.name_template,
                    args.quality, threading.Event(), progress)
                if not args.quiet:
                    print(file=sys.stderr)
                result["outputs"].append({"format": fmt,
                                          "files": len(r["written"])})
                result["failed"].extend(r["failed"])
            elif fmt == "zip":
                zip_fmt = "jpg"
                target = out_dir / "cards.zip"
                r = export_images_zip(
                    jobs, font_path, target, zip_fmt, args.name_template,
                    args.quality, threading.Event(), progress)
                if not args.quiet:
                    print(file=sys.stderr)
                result["outputs"].append({"format": "zip", "path": str(target),
                                          "files": len(r["files"])})
                result["failed"].extend(r["failed"])
            else:
                result["ok"] = False
                result["failed"].append({"error": f"неизвестный формат {fmt}"})
        if args.sheet:
            sheet_fmt = args.sheet_format
            target = out_dir / f"sheets_{args.sheet.lower()}.{sheet_fmt}"
            r = export_sheets(jobs, font_path, target, sheet_fmt, args.sheet,
                              args.sheet_copies, 2.0, 5.0, True, False, 300,
                              threading.Event(), progress)
            if not args.quiet:
                print(file=sys.stderr)
            result["outputs"].append({"format": f"sheet-{sheet_fmt}",
                                      "paper": args.sheet,
                                      "path": r.get("path", r.get("paths"))})
    except Exception as error:
        logger.exception("Ошибка CLI")
        result["ok"] = False
        result["failed"].append({"error": str(error)})
    if result["failed"]:
        result["ok"] = result["ok"] and bool(result["outputs"])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 2


def main():
    argv = sys.argv[1:]
    cli_flags = {"--cli", "--version", "--list-styles", "--list-presets",
                 "--diagnose", "-h", "--help"}
    ensure_portable_data()
    if FROZEN and Path(sys.executable).stem.lower().endswith("cli"):
        sys.exit(cli_main(argv))
    if argv and (argv[0] in cli_flags or "--cli" in argv):
        sys.exit(cli_main(argv))
    set_windows_app_id()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("PolaroidTool")
    app.setApplicationDisplayName("Polaroid Tool")
    app.setOrganizationName("Polaroid Tool contributors")
    app.setWindowIcon(app_icon())

    load_settings()
    i18n.set_language(SETTINGS.get("language", "ru"))
    apply_app_theme(SETTINGS["theme"])

    family = load_ui_font()
    logger.info("Шрифт интерфейса: %s", family)
    font = QFont(family)
    font.setPointSizeF(10.5)
    app.setFont(font)

    window = MainWindow()
    window.show()
    launch_paths = [Path(a.strip('"')) for a in argv
                    if a and not a.startswith("--")]

    def open_launch_paths():
        for path in launch_paths:
            if not path.exists():
                continue
            suffix = path.suffix.lower()
            if suffix == ".ptproj":
                window.open_project(path)
                return
            if suffix == ".ptpack":
                window.open_project_pack(path)
                return
        photos = [p for p in launch_paths
                  if p.is_file() and p.suffix.lower() in SUPPORTED]
        if photos:
            window.start_loading(photos)

    if launch_paths:
        QTimer.singleShot(0, open_launch_paths)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
