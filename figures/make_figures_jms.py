#!/usr/bin/env python3
"""Journal of Medical Systems figures.

Fig3 and Fig4 are the charts of make_figures.py (same counts, same layout)
in Arial; Fig1 and Fig2 are the TikZ sources in this folder. Output: PDF
and EPS with embedded fonts. Needs matplotlib, tectonic and pdftops.

    python3 make_figures_jms.py
"""
import shutil
import subprocess
from pathlib import Path

import make_figures as mf

HERE = Path(__file__).resolve().parent
mf.OUT = HERE
mf.plt.rcParams["font.family"] = "Arial"
mf.fig2()   # seven-day flag rates -> Fig3
mf.fig3()   # alarm allowance     -> Fig4
for old, new in (("fig2-h2-rates", "Fig3"), ("fig3-allowance", "Fig4")):
    shutil.move(HERE / f"{old}.pdf", HERE / f"{new}.pdf")
    (HERE / f"{old}.png").unlink()
for name in ("Fig1", "Fig2"):
    subprocess.run(["tectonic", f"{name}.tex"], cwd=HERE, check=True, capture_output=True)
for name in ("Fig1", "Fig2", "Fig3", "Fig4"):
    subprocess.run(["pdftops", "-eps", f"{name}.pdf", f"{name}.eps"], cwd=HERE, check=True)
print("wrote Fig1-Fig4 (.pdf, .eps)")
