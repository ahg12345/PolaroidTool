# -*- coding: utf-8 -*-
"""Интеграционная проверка новых возможностей релиза 2.0 в Qt (offscreen)."""
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import time
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("POLAROID_NO_RECOVERY", "1")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QInputDialog,
                               QMessageBox)

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT.parent / "polaroid-review" / "release_artifacts"
if OUT.exists():
    shutil.rmtree(OUT, ignore_errors=True)
OUT.mkdir(parents=True, exist_ok=True)
SETTINGS_BACKUP = (ROOT / "settings.json").read_bytes()
PRESETS_BACKUP = ((ROOT / "style_presets.json").read_bytes()
                  if (ROOT / "style_presets.json").exists() else None)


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


report = {"checks": {}}
app = QApplication.instance() or QApplication(sys.argv)
app.setStyle("Fusion")
for font_file in (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"):
    if os.path.isfile(font_file):
        QFontDatabase.addApplicationFont(font_file)
spec = importlib.util.spec_from_file_location("polaroid_release_gui", ROOT /
                                               "PolaroidTool.py")
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
m.load_settings()
m.i18n.set_language("ru")
m.apply_app_theme(m.SETTINGS["theme"])
family = m.load_ui_font()
app.setFont(QFont(family, 10))
win = m.MainWindow()
win.show()
win.resize(1320, 960)
pump_until(app, lambda: bool(win.fonts), 20)
pump(app, 0.4)

messages = []
orig_info, orig_warn, orig_crit = (QMessageBox.information,
                                    QMessageBox.warning, QMessageBox.critical)
QMessageBox.information = staticmethod(lambda *a, **k: messages.append(("info", a[2] if len(a) > 2 else "")) or QMessageBox.StandardButton.Ok)
QMessageBox.warning = staticmethod(lambda *a, **k: messages.append(("warn", a[2] if len(a) > 2 else "")) or QMessageBox.StandardButton.Ok)
QMessageBox.critical = staticmethod(lambda *a, **k: messages.append(("crit", a[2] if len(a) > 2 else "")) or QMessageBox.StandardButton.Ok)

samples = [ROOT / "samples" / f"sample-{i}.jpg" for i in (1, 3)]
win.start_loading(samples)
pump_until(app, lambda: not win.loading and win.cur is not None, 30)
pump(app, 0.3)
win.list.setCurrentRow(0)
pump(app, 0.2)

# 1. Пресет оформления.
win.effect_id = None
win.refresh_effect()
applied = win.apply_style_preset("Polaroid 600 Classic")
report["preset_apply"] = {
    "ok": applied, "effect": win.effect_id,
    "style": win.style_obj.name,
}
if not applied or win.effect_id != "polaroid600":
    raise RuntimeError(f"Пресет не применился: {report['preset_apply']}")

# 2. Шаблон подписи.
ok = win.apply_caption_template("{date} · {index:02d}/{total}")
report["caption_template"] = {
    "ok": ok, "captions": [it.caption for it in win.items.values()
                           if it.src is not None],
}
if not ok or not all(it.caption for it in win.items.values()
                     if it.src is not None):
    raise RuntimeError("Шаблон подписи не сработал")

# 3. Избранное и фильтр.
selected_before = win.cur.path
win.toggle_favorite()
row = win.order.index(selected_before)
starred = win.list.item(row).text().startswith("★")
win.set_favorites_only(True)
hidden_others = all(win.list.item(i).isHidden()
                    for i, p in enumerate(win.order) if p != selected_before)
win.set_favorites_only(False)
report["favorites"] = {"starred": starred, "hidden_others": hidden_others}
if not starred or not hidden_others:
    raise RuntimeError(f"Избранное не работает: {report['favorites']}")

# 4. До/после.
pump(app, 0.2)
compare_rect = win.preview._compare_rect
if compare_rect.isNull():
    raise RuntimeError("Кнопка Оригинал/Эффект не появилась")
img_before = win.preview.grab().toImage()
QTest.mouseClick(win.preview, Qt.MouseButton.LeftButton,
                 pos=compare_rect.center().toPoint())
pump(app, 0.1)
state_after_click = win.preview._compare
img_after = win.preview.grab().toImage()
report["compare"] = {
    "rect": [round(compare_rect.width()), round(compare_rect.height())],
    "toggled": bool(state_after_click),
    "image_changed": img_before != img_after,
}
if not state_after_click or img_before == img_after:
    raise RuntimeError(f"Сравнение до/после не сработало: {report['compare']}")
win.preview._compare = False
win.preview.update()

# 5. Копирование карточки в буфер обмена.
win.copy_current_card()
pump(app, 0.2)
clip_image = QApplication.clipboard().image()
report["clipboard"] = {"null": clip_image.isNull(),
                       "size": [clip_image.width(), clip_image.height()]}
if clip_image.isNull():
    raise RuntimeError("Карточка не скопировалась в буфер")

# 6. Экспорт текущей карточки в PNG.
png_path = OUT / "current_card.png"
orig_save = QFileDialog.getSaveFileName
QFileDialog.getSaveFileName = staticmethod(
    lambda *a, **k: (str(png_path), "PNG (*.png)"))
orig_dpi_prompt = m.ask_export_dpi
m.ask_export_dpi = lambda *a, **k: 300
try:
    win.export_current_image()
finally:
    QFileDialog.getSaveFileName = orig_save
    m.ask_export_dpi = orig_dpi_prompt
report["current_png"] = {"exists": png_path.exists(),
                         "bytes": png_path.stat().st_size
                         if png_path.exists() else 0}
if not png_path.exists():
    raise RuntimeError("Экспорт текущей карточки не сработал")

# 7. Поиск по имени.
orig_get_text = QInputDialog.getText
QInputDialog.getText = staticmethod(
    lambda *a, **k: ("sample-3", True))
try:
    win.find_photo_dialog()
finally:
    QInputDialog.getText = orig_get_text
report["search"] = {"current": win.cur.path.name}
if win.cur.path.name != "sample-3.jpg":
    raise RuntimeError(f"Поиск не переключил фото: {report['search']}")

# 8. Автосохранение и переносимый .ptpack.
orig_autosave = m.AUTOSAVE_FILE
m.AUTOSAVE_FILE = OUT / ".autosave_test.ptproj"
win._autosave_now()
autosave_ok = m.AUTOSAVE_FILE.exists() and m.AUTOSAVE_FILE.stat().st_size > 100
m.AUTOSAVE_FILE = orig_autosave
pack = OUT / "project.ptpack"
QFileDialog.getSaveFileName = staticmethod(
    lambda *a, **k: (str(pack), "ptpack"))
try:
    win.save_project_pack()
finally:
    QFileDialog.getSaveFileName = orig_save
with zipfile.ZipFile(pack) as zf:
    pack_names = zf.namelist()
    pack_ok = "project.ptproj" in pack_names and sum(
        1 for n in pack_names if n.startswith("photos/")) == 2
report["autosave"] = {"ok": autosave_ok}
report["project_pack"] = {"ok": pack_ok, "names": pack_names}
if not autosave_ok or not pack_ok:
    raise RuntimeError(f"Автосохранение/.ptpack: {report['autosave']} "
                       f"{report['project_pack']}")
orig_open = QFileDialog.getOpenFileName
QFileDialog.getOpenFileName = staticmethod(
    lambda *a, **k: (str(pack), "ptpack"))
try:
    win.clear_files()
    win.open_project_pack(pack)
    reopened = pump_until(
        app, lambda: not win.loading and win.cur is not None
        and sum(1 for it in win.items.values() if it.src is not None) == 2, 30)
    pump(app, 0.3)
finally:
    QFileDialog.getOpenFileName = orig_open
report["project_pack_reopen"] = {
    "ok": reopened,
    "loaded": sum(1 for it in win.items.values() if it.src is not None),
    "captions": [it.caption for it in win.items.values() if it.src is not None],
}
if not reopened or not all(report["project_pack_reopen"]["captions"]):
    raise RuntimeError(f"Открытие .ptpack не сработало: "
                       f"{report['project_pack_reopen']}")

# 9. Диагностика.
QMessageBox.information = orig_info
diag_text = []
orig_info2 = m.msg_information
m.msg_information = lambda parent, title, text, *a, **k: diag_text.append(text) or QMessageBox.StandardButton.Ok
try:
    win.show_diagnostics()
finally:
    m.msg_information = orig_info2
report["diagnostics"] = {"has_version": m.APP_VERSION in diag_text[-1],
                         "has_frame": "Кадры:" in diag_text[-1]}
if not all(report["diagnostics"].values()):
    raise RuntimeError(f"Диагностика неполная: {report['diagnostics']}")

# 10. Живая смена языка (после завершения генерации каталога).
win.set_language("en")
pump(app, 0.1)
english_add = win.add_button.text()
win.set_language("ru")
pump(app, 0.1)
report["language_switch"] = {
    "english_add_button": english_add,
    "back_to_russian": win.add_button.text(),
}
if "folder" not in english_add.lower() or "папк" not in win.add_button.text().lower():
    raise RuntimeError(f"Переключение языка не сработало: {report['language_switch']}")

# 10b. Новинки 2.1: порядок фото, поворот влево, цветокоррекция, водяной знак.
win.list.setCurrentRow(0)
pump(app, 0.15)
names_before = [p.name for p in win.order]
win.move_current_photo(1)
names_moved = [p.name for p in win.order]
if names_moved != [names_before[1], names_before[0]]:
    raise RuntimeError(f"Перемещение фото не сработало: {names_before} -> {names_moved}")
win.sort_photos("name_asc")
names_sorted = [p.name for p in win.order]
if names_sorted != sorted(names_sorted):
    raise RuntimeError(f"Сортировка не сработала: {names_sorted}")
win.list.setCurrentRow(0)
pump(app, 0.15)
rot_before = win.cur.rot
win.rotate_photo_left()
pump(app, 0.2)
if win.cur.rot != (rot_before - 1) % 4:
    raise RuntimeError("Поворот влево не изменил угол")
preview_before = win.preview.grab().toImage()
win.cur.adjust.update({"brightness": 25, "contrast": 15,
                       "saturation": 10, "warmth": 20})
win.refresh_effect()
win.preview.watermark_text = "Автор"
win.preview.update()
pump(app, 0.2)
mark_shot = win.preview.grab()
mark_shot.save(str(OUT / "new_features_preview.png"))
preview_changed = preview_before != mark_shot.toImage()
report["features_2_1"] = {
    "order_move": [names_before, names_moved],
    "sorted": names_sorted,
    "rotate_left": [rot_before, win.cur.rot],
    "adjust": dict(win.cur.adjust),
    "watermark_preview": bool(win.preview.watermark_text),
    "preview_changed": preview_changed,
}
if not preview_changed:
    raise RuntimeError("Цветокоррекция/водяной знак не изменили предпросмотр")
orig_dialog_exec = m.QDialog.exec
orig_get_text = m.dlg_get_text

def auto_adjust_exec(dialog):
    sliders = dialog.findChildren(m.GlassSlider)
    if sliders:
        sliders[0].setValue(33, animate=False, emit=True)
    return m.QDialog.DialogCode.Accepted

try:
    m.QDialog.exec = auto_adjust_exec
    win.open_adjust_dialog()
    m.dlg_get_text = lambda *a, **k: ("Автор", True)
    win.set_watermark_dialog()
finally:
    m.QDialog.exec = orig_dialog_exec
    m.dlg_get_text = orig_get_text
pump(app, 0.2)
report["features_2_1"]["adjust_dialog_applied"] = win.cur.adjust["brightness"] == 33
report["features_2_1"]["watermark_dialog_applied"] = win.watermark_text == "Автор"
if not (win.cur.adjust["brightness"] == 33
        and win.watermark_text == "Автор"):
    raise RuntimeError(f"Диалоги новых функций не сработали: {report['features_2_1']}")

# 10c. Новинки 2.2: цветовые сценарии, положение/прозрачность знака, DPI.
orig_get_item = m.dlg_get_item
orig_get_int = m.dlg_get_int
try:
    win.apply_color_look("Яркие цвета", m.COLOR_LOOKS[1][1])
    pump(app, 0.2)
    m.dlg_get_item = lambda *a, **k: ("По центру", True)
    win.set_watermark_position_dialog()
    m.dlg_get_int = lambda *a, **k: (100, True)
    win.set_watermark_opacity_dialog()
    m.dlg_get_item = lambda *a, **k: ("150 dpi — лёгкие файлы", True)
    dpi = m.ask_export_dpi(win, "Проверка DPI")
finally:
    m.dlg_get_item = orig_get_item
    m.dlg_get_int = orig_get_int
pump(app, 0.2)
shot22 = win.preview.grab()
shot22.save(str(OUT / "v22_features_preview.png"))
report["features_2_2"] = {
    "color_look": dict(win.cur.adjust),
    "watermark_position": win.watermark_position,
    "watermark_opacity": win.watermark_opacity,
    "export_dpi": dpi,
}
if not (win.cur.adjust["saturation"] == 22
        and win.watermark_position == "center"
        and win.watermark_opacity == 100 and dpi == 150):
    raise RuntimeError(f"Новинки 2.2 не сработали: {report['features_2_2']}")

# 11. Иконка окна и приветственная инструкция первого запуска.
welcome = m.WelcomeDialog(win)
welcome.show()
pump(app, 0.15)
welcome_shot = welcome.grab()
welcome_shot.save(str(OUT / "welcome_dialog.png"))
report["welcome_dialog"] = {
    "title": welcome.windowTitle(),
    "icon_ok": not welcome.windowIcon().isNull(),
    "main_icon_ok": not win.windowIcon().isNull(),
    "buttons": [welcome.btn_later.text(), welcome.btn_examples.text(),
                welcome.btn_photos.text()],
    "size": [welcome.width(), welcome.height()],
}
if (welcome.windowIcon().isNull() or win.windowIcon().isNull()
        or not (OUT / "welcome_dialog.png").exists()):
    raise RuntimeError(f"Иконка или окно инструкции не готовы: {report['welcome_dialog']}")
welcome.close()
old_exec = m.WelcomeDialog.exec
old_seen = m.SETTINGS.get("onboarding_seen")
try:
    m.WelcomeDialog.exec = lambda self: QDialog.DialogCode.Accepted
    m.SETTINGS["onboarding_seen"] = False
    win.show_onboarding()
    seen_after = bool(m.SETTINGS.get("onboarding_seen"))
finally:
    m.WelcomeDialog.exec = old_exec
    m.SETTINGS["onboarding_seen"] = old_seen
report["onboarding_flow"] = {"seen_after": seen_after}
if not seen_after:
    raise RuntimeError("Показ инструкции не сохранился в настройках")

win.close()
pump(app, 0.1)
QMessageBox.information = orig_info
QMessageBox.warning = orig_warn
QMessageBox.critical = orig_crit
(ROOT / "settings.json").write_bytes(SETTINGS_BACKUP)
if PRESETS_BACKUP is not None:
    (ROOT / "style_presets.json").write_bytes(PRESETS_BACKUP)
elif (ROOT / "style_presets.json").exists():
    (ROOT / "style_presets.json").unlink()
(OUT / "release_gui_report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=True, indent=2))
