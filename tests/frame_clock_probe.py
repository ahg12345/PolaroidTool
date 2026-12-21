# -*- coding: utf-8 -*-
"""Проверка кадрового клока: реальная частота монитора и независимость от FPS."""
import importlib.util
import json
import sys
import time
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT.parent / "polaroid-review" / "fixed_artifacts"
OUT.mkdir(parents=True, exist_ok=True)
spec = importlib.util.spec_from_file_location(
    "polaroid_fixed_frame_probe", ROOT / "PolaroidTool.py")
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)

app = QApplication.instance() or QApplication(sys.argv)
clock = m.FrameClock.instance()
screen_rate = clock.screen_rate()

# Реальный клок: держим анимацию активной 2 секунды и считаем кадровые сигналы.
times = []
tween = m.FrameTween()
tween.setDuration(3000)
tween.setStartValue(0.0)
tween.setEndValue(1.0)
tween.setEasingCurve(m.QEasingCurve.Type.InOutCubic)
clock.frame.connect(lambda dt: times.append(time.perf_counter()))
tween.start()
loop = QEventLoop()
QTimer.singleShot(2000, loop.quit)
loop.exec()
tween.stop()
tween = None
intervals = [(b - a) * 1000.0 for a, b in zip(times, times[1:])]
measured_hz = ((len(times) - 1) / (times[-1] - times[0])
               if len(times) > 1 else 0.0)
intervals_sorted = sorted(intervals)
report = {
    "screen_refresh_rate": screen_rate,
    "clock_source": clock.source_label(),
    "measured_hz": round(measured_hz, 2),
    "ticks": len(times),
    "interval_ms_avg": round(sum(intervals) / len(intervals), 3)
    if intervals else None,
    "interval_ms_min": round(intervals_sorted[0], 3)
    if intervals else None,
    "interval_ms_median": round(intervals_sorted[len(intervals_sorted) // 2], 3)
    if intervals else None,
    "interval_ms_max": round(intervals_sorted[-1], 3)
    if intervals else None,
}

# Один и тот же spring при ручном шаге 30/60/100 Гц должен приходить к цели
# примерно за одинаковое физическое время.
spring_results = {}
for hz in (30, 60, 100):
    dt = 1.0 / hz
    spring = m.Springs(520, 22)
    spring.add("x", 0.0)
    spring.target["x"] = 1.0
    elapsed = 0.0
    sample_at = {}
    for frame in range(hz * 2):
        spring._advance(dt)
        elapsed += dt
        if frame == int(hz * 0.2) - 1:   # значение через ~0.2 секунды
            sample_at = {"t": round(elapsed, 4), "x": round(spring.get("x"), 5)}
        if spring.get("x") == 1.0:
            break
    spring_results[str(hz)] = {
        "settled_seconds": round(elapsed, 4),
        "x_at_0_2s": sample_at.get("x"),
    }
report["spring_by_refresh"] = spring_results

# Регрессия бага 1.4: duration в мс, dt — в секундах. За 420 мс tween должен
# дойти от 0 до 1, а за 210 мс — до 0.5 при линейной кривой.
tween_check = m.FrameTween()
tween_check.setDuration(420)
tween_check.setStartValue(0.0)
tween_check.setEndValue(1.0)
tween_check.setEasingCurve(m.QEasingCurve.Type.Linear)
tween_values = []
tween_finished = []
tween_check.valueChanged.connect(tween_values.append)
tween_check.finished.connect(lambda: tween_finished.append(True))
tween_check._running = True          # ручной шаг, без регистрации в клоке
tween_check._advance(0.210)
mid_value = tween_values[-1]
tween_check._advance(0.210)
end_value = tween_values[-1]
report["tween_420ms"] = {
    "value_at_210ms": round(mid_value, 4),
    "value_at_420ms": round(end_value, 4),
    "finished": bool(tween_finished),
}
if abs(mid_value - 0.5) > 1e-6 or abs(end_value - 1.0) > 1e-6 or not tween_finished:
    raise RuntimeError(f"FrameTween duration units broken: {report['tween_420ms']}")
clock.shutdown()

(OUT / "frame_clock_report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=True, indent=2))
