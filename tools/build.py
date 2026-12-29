"""Build the web version of FreeCell Coach into ``dist/``.

What this script does, exactly:
- empties ``dist/`` and copies ``web/`` (page, scripts, cards, music) into it;
- zips ``app/`` (Python code, lessons, starter deals) into ``dist/app.zip``;
- copies ``vendor/`` (Pyodide and fc-solve) and turns the solver script into an
  ES module, which only takes one added line;
- copies the license files.
``dist/`` is what gets published under ``/freecell/``. Nothing is downloaded.

Usage: python tools/build.py
"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"


def main() -> None:
    shutil.rmtree(DIST, ignore_errors=True)
    shutil.copytree(ROOT / "web", DIST)
    shutil.copytree(ROOT / "vendor", DIST / "vendor")

    solver = DIST / "vendor" / "fc-solve"
    script = (solver / "libfreecell-solver.min.js").read_text(encoding="utf-8")
    (solver / "libfreecell-solver.mjs").write_text(
        script + "\nexport default Module;\n", encoding="utf-8"
    )
    (solver / "libfreecell-solver.min.js").unlink()

    app = ROOT / "app"
    with zipfile.ZipFile(DIST / "app.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(app.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                archive.write(path, path.relative_to(app).as_posix())

    for name in ("LICENSE", "THIRD-PARTY-LICENSES.txt"):
        shutil.copy2(ROOT / name, DIST / name)

    size = sum(path.stat().st_size for path in DIST.rglob("*") if path.is_file())
    print(f"dist/ ready: {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
