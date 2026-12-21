# -*- coding: utf-8 -*-
"""Интеграционная проверка исправленного .py в настоящем Qt-окне (offscreen).

Запуск:  python tests/gui_smoke.py
Печатает JSON-отчёт и сохраняет снимки/PDF в polaroid-review/fixed_artifacts.
"""
import importlib.util
import json
import os
import pathlib
import sys
import threading
import time
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("POLAROID_NO_RECOVERY", "1")

from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QMenu
from PySide6.QtCore import Qt, QUrl
from PySide6.QtTest import QTest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = ROOT / "PolaroidTool.py"
OUT = ROOT.parent / "polaroid-review" / "fixed_artifacts"
OUT.mkdir(parents=True, exist_ok=True)
SETTINGS_BACKUP = ((ROOT / "settings.json").read_bytes()
                   if (ROOT / "settings.json").exists() else None)


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def pump_until(app, predicate, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


report = {"steps": [], "checks": {}}
app = QApplication.instance() or QApplication(sys.argv)
app.setStyle("Fusion")

# В offscreen-плагине Qt нет системных шрифтов Windows. Подгружаем Segoe UI
# вручную, чтобы получить такой же русский интерфейс, как в обычном Windows.
for font_file in (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"):
    if os.path.isfile(font_file):
        QFontDatabase.addApplicationFont(font_file)

spec = importlib.util.spec_from_file_location("polaroid_fixed_smoke", SOURCE)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
report["checks"]["import"] = True

m.load_settings()
m.apply_app_theme(m.SETTINGS["theme"])
family = m.load_ui_font()
font = QFont(family)
font.setPointSizeF(10.5)
app.setFont(font)
report["ui_font"] = family
report["ui_font_supports_cyrillic"] = m._ui_family_has_cyrillic(family)

win = m.MainWindow()
win.show()
win.resize(1320, 960)
pump_until(app, lambda: bool(win.fonts), 20)
pump(app, 0.8)
report["font_choice"] = {
    "name": win.font_combo.currentText(),
    "path": win.font_path,
    "supports_russian": m.font_supports_text(
        win.font_path, "Фотография и подпись, Ёё 2026") if win.font_path else False,
}
empty_controls = {
    name: getattr(win, name).isEnabled() for name in (
        "add_button", "clear_button", "orient", "orient_all_button",
        "orient_auto_button", "h_slider", "v_slider", "z_slider",
        "reset_button", "center_button", "caption_edit", "font_combo",
        "size_slider", "reset_caption_button", "apply_all_button",
        "export_button", "print_button")
}
report["empty_controls_enabled"] = empty_controls
dead_enabled = [name for name, value in empty_controls.items()
                if name != "add_button" and value]
if dead_enabled:
    raise RuntimeError(f"В пустом состоянии активны мёртвые команды: {dead_enabled}")
win.resize(1303, 924)
pump(app, 0.3)
orient_fm = win.orient.fontMetrics()
orient_longest = max(orient_fm.horizontalAdvance(text)
                     for text in win.orient.items)
report["orientation_layout"] = {
    "width": win.orient.width(),
    "min_width": win.orient.minimumSizeHint().width(),
    "cell": round(win.orient._cell(), 1),
    "longest_label": orient_longest,
}
if (win.orient.width() < win.orient.minimumSizeHint().width()
        or win.orient._cell() - 12 < orient_longest):
    raise RuntimeError(f"Подписи ориентации не помещаются: "
                       f"{report['orientation_layout']}")
win.grab().save(str(OUT / "00_empty_1303x924_fixed.png"))
original_theme = m.SETTINGS["theme"]
win.set_theme_mode("light", save=False)
pump(app, 0.4)
win.grab().save(str(OUT / "00b_empty_1303x924_light_fixed.png"))
win.set_theme_mode(original_theme, save=False)
pump(app, 0.4)
win.resize(1320, 960)
pump(app, 0.2)
win.grab().save(str(OUT / "01_main_empty_fixed.png"))

# Плюс на пустом экране открывает меню «фото или папка».
original_get_files = QFileDialog.getOpenFileNames
original_get_dir = QFileDialog.getExistingDirectory
plus_photo_calls = []
plus_folder_calls = []
try:
    add_point = win.preview._add_rect.center().toPoint()
    QTest.mouseMove(win.preview, add_point)
    pump(app, 0.1)
    plus_hover = win.preview._add_hover

    # 1) Открыть меню и проверить оба пункта.
    QTest.mouseClick(win.preview, Qt.MouseButton.LeftButton, pos=add_point)
    pump(app, 0.2)
    menu = win._add_menu
    if menu is None:
        raise RuntimeError("Меню «+» не открылось")
    action_labels = [action.text() for action in menu.actions()]

    # 2) Выбираем пункт «папка».
    QFileDialog.getExistingDirectory = staticmethod(
        lambda *a, **k: plus_folder_calls.append(True) or "")
    menu.actions()[1].trigger()
    pump(app, 0.2)
    menu.close()
    pump(app, 0.2)

    # 3) Выбираем пункт «фотографии».
    QTest.mouseClick(win.preview, Qt.MouseButton.LeftButton, pos=add_point)
    pump(app, 0.2)
    menu = win._add_menu
    QFileDialog.getOpenFileNames = staticmethod(
        lambda *a, **k: plus_photo_calls.append(True) or ([], ""))
    menu.actions()[0].trigger()
    pump(app, 0.2)
    menu.close()
    pump(app, 0.2)
finally:
    QFileDialog.getOpenFileNames = original_get_files
    QFileDialog.getExistingDirectory = original_get_dir
report["plus_button"] = {
    "hit_rect_width": round(win.preview._add_rect.width(), 1),
    "hover": plus_hover,
    "menu_actions": action_labels,
    "folder_dialog_calls": len(plus_folder_calls),
    "photo_dialog_calls": len(plus_photo_calls),
}
if (not plus_hover or len(plus_folder_calls) != 1
        or len(plus_photo_calls) != 1
        or action_labels != ["Выбрать фотографии…", "Выбрать папку…"]):
    raise RuntimeError(f"Кнопка «+» не сработала: {report['plus_button']}")

samples = [ROOT / "samples" / f"sample-{i}.jpg" for i in (1, 3, 7, 16)]
win.start_loading(samples)
ok = pump_until(app, lambda: not win.loading and win.cur is not None, 30)
pump(app, 0.4)
report["load"] = {
    "ok": ok, "order": [p.name for p in win.order],
    "loaded": sum(1 for it in win.items.values() if it.src is not None),
    "failed": [p.name for p, it in win.items.items() if it.failed],
}
if not ok or report["load"]["loaded"] != len(samples):
    raise RuntimeError("Фотографии не загрузились")

# Явно выбираем sample-1 текущим, чтобы подпись попала на страницу 1.
win.list.setCurrentRow(win.order.index(samples[0]))
pump(app, 0.2)
report["loaded_controls_enabled"] = {
    name: getattr(win, name).isEnabled() for name in empty_controls}
if not all(report["loaded_controls_enabled"].values()):
    raise RuntimeError(
        f"После загрузки фото часть команд осталась выключена: "
        f"{report['loaded_controls_enabled']}")

# Ручной выбор шрифта без кириллицы: рендер должен взять запасной шрифт.
original_font_name = win.font_combo.currentText()
original_font_path = win.font_path
win.caption_edit.setText("Лето без квадратиков")
bad_index = win.font_combo.findText("Google Sans Flex")
if bad_index >= 0:
    win.font_combo.setCurrentIndex(bad_index)
    win.on_font_selected(bad_index)
    fallback_path = m.caption_font_path(win.cur.caption, win.font_path)
    report["font_fallback_ui"] = {
        "selected_bad_font": win.font_combo.currentText(),
        "fallback_activated": fallback_path == original_font_path,
        "warning": win.status.text(),
    }
    restored_index = win.font_combo.findText(original_font_name)
    if restored_index >= 0:
        win.font_combo.setCurrentIndex(restored_index)
        win.on_font_selected(restored_index)
    win.font_path = original_font_path
    win.preview.font_path = original_font_path
    pump(app, 0.2)
win.caption_edit.blockSignals(True)
win.caption_edit.clear()
win.caption_edit.blockSignals(False)
win.cur.caption = ""
win.preview.update()
win._clear_undo_history()

# Undo/Redo: подпись, кадрирование, поворот, выбор эффекта.
win.caption_edit.setText("Первая подпись")
win.caption_edit.setText("Вторая подпись")
pump(app, 0.1)
before_undo_cap = win.cur.caption
win.undo()
undo_cap = win.cur.caption
win.redo()
redo_cap = win.cur.caption
win.h_slider.setValue(42, animate=False, emit=True)
pump(app, 0.1)
h_before = win.cur.h
win.undo()
h_undo = win.cur.h
win.redo()
h_redo = win.cur.h
rot_before = win.cur.rot
win.rotate_photo()
pump(app, 0.1)
rot_after = win.cur.rot
win.undo()
rot_undo = win.cur.rot
win.redo()
rot_redo = win.cur.rot
win._select_effect_with_undo("polaroid600")
pump(app, 0.3)
effect_after = win.effect_id
win.undo()
effect_undo = win.effect_id
win.redo()
effect_redo = win.effect_id
report["undo_redo"] = {
    "caption": [before_undo_cap, undo_cap, redo_cap],
    "crop_h": [h_before, h_undo, h_redo],
    "rotation": [rot_before, rot_after, rot_undo, rot_redo],
    "effect": [effect_after, effect_undo, effect_redo],
    "undo_action_enabled": win.undo_action.isEnabled(),
}
ok_undo = (
    before_undo_cap == "Вторая подпись" and undo_cap == ""
    and redo_cap == "Вторая подпись" and h_before == 42
    and h_undo == 0 and h_redo == 42
    and rot_after == (rot_before + 1) % 4 and rot_undo == rot_before
    and rot_redo == rot_after
    and effect_after == "polaroid600" and effect_undo is None
    and effect_redo == "polaroid600"
)
report["checks"]["undo_redo_ok"] = ok_undo
if not ok_undo:
    raise RuntimeError("Undo/Redo не прошёл проверку")

# Возвращаем исходную ориентацию и кадрирование для красивых итоговых снимков.
for _ in range(3):
    win.rotate_photo()
win.h_slider.setValue(0, animate=False, emit=True)

# Возвращаем нужную подпись для экспорта; эффект уже выставлен.
win.caption_edit.setText("Лето 2026 — тест подписи")
pump(app, 0.8)
jobs = win.collect_jobs()
report["ui_state"] = {
    "effect": win.effect_id, "caption": win.cur.caption,
    "jobs": len(jobs), "job_to_srgb": [j.get("to_srgb") for j in jobs],
    "format": win.format_label.text(),
}
if not all(j.get("to_srgb") for j in jobs):
    raise RuntimeError("collect_jobs не включает преобразование в sRGB")

win.grab().save(str(OUT / "02_main_caption_fixed.png"))
card = m.render_card_image(jobs[0], win.font_path)
card.save(OUT / "03_card_russian_caption.jpg", quality=95)
report["checks"]["caption_uses_russian_capable_font"] = (
    report["font_choice"]["supports_russian"])

pdf_path = OUT / "direct_export_fixed.pdf"
progress = []
t0 = time.monotonic()
export_result = m.export_pdf(
    jobs, win.font_path, pdf_path, threading.Event(),
    lambda d, t: progress.append((d, t)))
report["direct_export"] = {
    "ok": pdf_path.exists(), "seconds": round(time.monotonic() - t0, 2),
    "size_mb": round(export_result["size_mb"], 3),
    "pages": export_result["pages"], "failed": export_result["failed"],
    "progress": progress,
    "file_bytes": pdf_path.stat().st_size if pdf_path.exists() else 0,
}

# Экспорт через кнопку и рабочий поток MainWindow (диалоги подменены).
messages = []
original_info = QMessageBox.information
original_critical = QMessageBox.critical
original_warning = QMessageBox.warning
original_save = QFileDialog.getSaveFileName
QMessageBox.information = staticmethod(
    lambda *a, **k: messages.append(("info", a[2] if len(a) > 2 else ""))
    or QMessageBox.StandardButton.Ok)
QMessageBox.critical = staticmethod(
    lambda *a, **k: messages.append(("critical", a[2] if len(a) > 2 else ""))
    or QMessageBox.StandardButton.Ok)
QMessageBox.warning = staticmethod(
    lambda *a, **k: messages.append(("warning", a[2] if len(a) > 2 else ""))
    or QMessageBox.StandardButton.Ok)
ui_pdf = OUT / "ui_export_fixed.pdf"
if ui_pdf.exists():
    ui_pdf.unlink()
QFileDialog.getSaveFileName = staticmethod(
    lambda *a, **k: (str(ui_pdf), "PDF (*.pdf)"))
try:
    win.start_export()
    ok = pump_until(app, lambda: not win.exporting, 45)
    pump(app, 0.3)
    report["ui_export"] = {
        "ok": ok and ui_pdf.exists(), "file_bytes":
        ui_pdf.stat().st_size if ui_pdf.exists() else 0,
        "messages": messages,
    }
finally:
    QMessageBox.information = original_info
    QMessageBox.critical = original_critical
    QMessageBox.warning = original_warning
    QFileDialog.getSaveFileName = original_save
if not report["ui_export"]["ok"]:
    raise RuntimeError("Экспорт через кнопку не сработал")

# Сохранение и открытие проекта.
before = win.project_data()
project_path = OUT / "roundtrip_fixed.ptproj"
win.project_path = project_path
win.save_project(False)
win.clear_files()
original_open = QFileDialog.getOpenFileName
QFileDialog.getOpenFileName = staticmethod(
    lambda *a, **k: (str(project_path), "Проект (*.ptproj)"))
try:
    win.open_project()
    ok = pump_until(
        app, lambda: not win.loading
        and sum(1 for it in win.items.values() if it.src is not None) == len(samples),
        30)
    pump(app, 0.4)
    after = win.project_data()
finally:
    QFileDialog.getOpenFileName = original_open
report["project_roundtrip"] = {"ok": ok, "equal": before == after}
if not report["project_roundtrip"]["equal"]:
    report["project_roundtrip"]["before"] = before
    report["project_roundtrip"]["after"] = after

# Битый файл не должен ломать загрузку: строка получает понятную ошибку.
bad_path = OUT / "broken_test.jpg"
bad_path.write_bytes(b"this is not a jpeg")
win.start_loading([bad_path])
pump_until(app, lambda: not win.loading and bad_path in win.items, 15)
bad_row = win.order.index(bad_path)
bad_item = win.items[bad_path]
bad_entry = win.list.item(bad_row)
report["bad_file_ui"] = {
    "failed": bad_item.failed,
    "error": bad_item.error[:100],
    "row_text": bad_entry.text(),
    "status": win.status.text(),
}
if not bad_item.failed or "ошибка" not in bad_entry.text().lower():
    raise RuntimeError(f"Битый файл не обработан: {report['bad_file_ui']}")
win.list.blockSignals(True)
win.list.takeItem(bad_row)
win.list.blockSignals(False)
win.order.pop(bad_row)
del win.items[bad_path]

# Drag-and-Drop: папка с примерами минус уже загруженные 4 файла.
dropped = win.collect_drop_paths([
    QUrl.fromLocalFile(str(ROOT / "samples")),
    QUrl.fromLocalFile(str(samples[0])),
])
report["drop_paths"] = {
    "count": len(dropped),
    "are_paths": all(isinstance(path, pathlib.Path) for path in dropped),
    "already_loaded_excluded": all(path not in win.items for path in dropped),
    "contains_heic": any(path.suffix.lower() == ".heic" for path in dropped),
}
if len(dropped) != 16 - len(samples):
    raise RuntimeError(f"Drop-пути: ожидалось 12, получено {len(dropped)}")

# Сохранение выбранного шрифта и геометрии окна.
win.resize(1280, 900)
pump(app, 0.2)
win._save_window_geometry()
m.save_settings()
saved_settings = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
report["persistence"] = {
    "font": saved_settings.get("font"),
    "geometry_len": len(saved_settings.get("window_geometry", "")),
}
if not report["persistence"]["font"] or report["persistence"]["geometry_len"] < 20:
    raise RuntimeError("Шрифт или геометрия окна не сохранились")

# Окно печати: только чтение возможностей драйвера и предпросмотр, без печати.
try:
    dlg = m.PrintDialog(win, win.collect_jobs, win.font_path, True)
    report["print_dialog_init"] = {
        "printers": len(dlg.printers), "native": dlg.native is not None,
        "papers": len(dlg.papers), "specs": len(dlg.specs),
        "status": dlg.status.text(),
    }
    dlg.show()
    pump(app, 1.2)
    dlg.grab().save(str(OUT / "04_print_dialog_fixed.png"))
    report["print_dialog_preview"] = {
        "has_image": dlg.preview.image is not None,
        "note": dlg.margin_note.text(),
    }
    report["print_l8050"] = {}
    printer_names = [info.printerName() for info in dlg.printers]
    for target in ("EPSON L8050 Series", "L8050 Series(Сеть)"):
        if target not in printer_names:
            continue
        dlg.printer_combo.setCurrentIndex(printer_names.index(target))
        dlg.on_printer()
        paper_index = next(
            i for i in range(dlg.paper_combo.count())
            if dlg.paper_combo.itemText(i).startswith("10×15"))
        dlg.paper_combo.setCurrentIndex(paper_index)
        dlg.borderless.set_index(1, animate=False)
        dlg.update_state()
        page = dlg.current_paper().get("page")
        form = dlg.borderless_form(page)
        width, height, _ = dlg.paper_dims()
        opts = dlg.native_options(width, height, page)
        choice = {
            "form": form["name"] if form else None,
            "form_id": form["id"] if form else None,
            "chosen_paper_id": (opts.get("paper") or {}).get("id"),
            "eff_borderless": dlg.eff_borderless,
            "note": dlg.margin_note.text(),
        }
        report["print_l8050"][target] = choice
        if not (choice["form_id"] == 10000
                and choice["chosen_paper_id"] == 10000
                and "10x15 Без полей" in choice["note"]):
            raise RuntimeError(f"L8050: не подобрана форма без полей: {choice}")
    # Проверка защиты от гигантского пользовательского листа.
    custom_index = next(i for i, p in enumerate(dlg.papers) if p.get("custom"))
    dlg._loading = True
    if dlg.custom_row.isHidden():
        dlg.paper_combo.setCurrentIndex(custom_index)
    dlg.paper_combo.setCurrentIndex(custom_index)
    dlg.custom_w.setValue(10000.0)
    dlg.custom_h.setValue(10000.0)
    dlg._loading = False
    dlg.update_state()
    pump(app, 0.3)
    report["giant_sheet_guard"] = {
        "status": dlg.status.text(), "specs": len(dlg.specs),
        "has_image": dlg.preview.image is not None,
    }
    dlg.reject()
    pump(app, 0.2)
    if not report["giant_sheet_guard"]["status"].startswith("Слишком большой лист"):
        raise RuntimeError("Защита от огромного листа не сработала")
except Exception as exc:
    report["print_dialog_error"] = {"error": repr(exc),
                                    "trace": traceback.format_exc()}
    raise

# Проверка предела пользовательского формата кадра (без создания файлов).
for key, value in (("w", 500), ("h", 500), ("left", 0), ("right", 0),
                   ("top", 0), ("bottom", 0)):
    win.custom_fields[key].setValue(value)
report["frame_size_guard"] = {
    "rejected": win.build_custom_style() is None,
    "message": win.format_label.text(),
}
win.update_format_label()

# Проверка компоновки на типичном ноутбучном экране.
win.resize(1366, 708)
pump(app, 0.5)
report["small_screen"] = [win.width(), win.height()]
win.grab().save(str(OUT / "05_main_1366x708.png"))

# Закрытие во время экспорта: подтверждение, отмена и отсутствие файла.
close_pdf = OUT / "close_cancel_fixed.pdf"
if close_pdf.exists():
    close_pdf.unlink()
original_save = QFileDialog.getSaveFileName
original_question = QMessageBox.question
original_info = QMessageBox.information
original_critical = QMessageBox.critical
original_warning = QMessageBox.warning
question_calls = []
QFileDialog.getSaveFileName = staticmethod(
    lambda *a, **k: (str(close_pdf), "PDF (*.pdf)"))
QMessageBox.question = staticmethod(
    lambda *a, **k: question_calls.append(a[1:3] if len(a) > 2 else ())
    or QMessageBox.StandardButton.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)
QMessageBox.critical = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)
QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)
try:
    win.start_export()
    started_export = win.exporting
    win.close()
    finished = pump_until(app, lambda: not win.exporting, 45)
    pump(app, 0.4)
    report["close_during_export"] = {
        "started": started_export,
        "question_calls": len(question_calls),
        "finished": finished,
        "window_visible": win.isVisible(),
        "output_exists": close_pdf.exists(),
        "status": win.status.text(),
    }
finally:
    QFileDialog.getSaveFileName = original_save
    QMessageBox.question = original_question
    QMessageBox.information = original_info
    QMessageBox.critical = original_critical
    QMessageBox.warning = original_warning
if (not report["close_during_export"]["started"]
        or report["close_during_export"]["output_exists"]
        or win.isVisible()):
    raise RuntimeError(f"Закрытие во время экспорта: {report['close_during_export']}")
if SETTINGS_BACKUP is not None:
    (ROOT / "settings.json").write_bytes(SETTINGS_BACKUP)
(OUT / "gui_smoke_report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=True, indent=2))
