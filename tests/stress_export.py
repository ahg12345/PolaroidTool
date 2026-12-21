# -*- coding: utf-8 -*-
"""Стресс-экспорт: 60 карточек, часть с эффектом и подписью, один битый файл."""
import importlib.util
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT.parent / "polaroid-review" / "fixed_artifacts"
OUT.mkdir(parents=True, exist_ok=True)
spec = importlib.util.spec_from_file_location(
    "polaroid_fixed_stress", ROOT / "PolaroidTool.py")
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)

fonts = m.discover_fonts()
font_path = fonts[m.pick_default_font(fonts)]
style = m.STYLES[0]
jobs = []
for i in range(60):
    job = {
        "path": ROOT / "samples" / f"sample-{i % 16 + 1}.jpg",
        "style": style,
        "settings": ((i * 7) % 81 - 40, (i * 11) % 61 - 30, 100 + i % 4 * 10),
        "caption": f"Стресс-тест {i + 1:02d} — лето",
        "layout": list(m.default_layout(style)),
        "rot": i % 4,
        "effect": ({"params": m.effect_params("polaroid600"),
                    "tone": m.EFFECTS["polaroid600"]["tone"]} if i % 3 == 0
                   else None),
        "to_srgb": True,
    }
    jobs.append(job)
jobs.insert(29, dict(jobs[0], path=OUT / "нет-такого-файла.jpg"))

out = OUT / "stress_60_fixed.pdf"
t0 = time.monotonic()
result = m.export_pdf(jobs, font_path, out, threading.Event(), lambda *_: None)
elapsed = time.monotonic() - t0
report = {
    "requested": 61, "elapsed_seconds": round(elapsed, 2),
    "pages": result["pages"], "failed": result["failed"],
    "size_mb": round(result["size_mb"], 2), "output": str(out),
}
(OUT / "stress_report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=True, indent=2))
