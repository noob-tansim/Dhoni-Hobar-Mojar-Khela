"""
tools/build_exe.py - build Windows executables with PyInstaller (F24), so friends can
play without installing Python:

    dist/DhoniServer.exe   server.py      (console window: shows the timestamped log)
    dist/DhoniClient.exe   client_gui.py  (Tkinter plus a live network console)

PyInstaller is NOT part of the standard library. Install it into a virtual
environment (never into the system Python), then run this script with that venv:

    python -m venv venv-build
    venv-build\\Scripts\\python -m pip install pyinstaller
    venv-build\\Scripts\\python tools\\build_exe.py

Options
    --only server|client   build just one program
    --dist DIR / --work DIR   output and temporary folders (default: dist/ and build/)
    --onedir               a folder instead of a single .exe (starts faster)

When frozen, common.py stores logs/, saves/ and sessions/ NEXT TO THE .exe
(common.APP_DIR), and reads data/game_data.json from inside the bundle (common.ROOT).
Standard library only (plus PyInstaller at build time); Python 3.10+.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TARGETS = {
    "server": {"script": "server.py", "name": "DhoniServer"},
    "client": {"script": "client_gui.py", "name": "DhoniClient"},
}

MISSING = """\
PyInstaller is not installed for this Python ({exe}).

It is a build tool, not needed to PLAY the game. Install it into a virtual environment:

    python -m venv venv-build
    venv-build\\Scripts\\python -m pip install pyinstaller
    venv-build\\Scripts\\python tools\\build_exe.py

(On Linux/macOS use venv-build/bin/python.) Then copy dist\\DhoniServer.exe and
dist\\DhoniClient.exe to the other laptops - no Python needed there.
"""


def pyinstaller_args(target: dict, dist: Path, work: Path, onedir: bool) -> list[str]:
    data = ROOT / "data"
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onedir" if onedir else "--onefile",
        "--name", target["name"],
        "--icon", str(ROOT / "assets/game.ico"),
        "--distpath", str(dist),
        "--workpath", str(work),
        "--specpath", str(work),          # keep .spec files out of the project folder
        "--paths", str(ROOT),             # common.py, engine.py, fairdice.py ... live here
        "--add-data", f"{data}{os.pathsep}data",
        "--add-data", f"{ROOT / 'assets'}{os.pathsep}assets",
        "--console",   # Required for live network logs on both endpoints.
        # Python UTF-8 mode: Bangla text (e.g. --help) works even when output is redirected to a file
        "--python-option", "X utf8",
    ]
    args.append(str(ROOT / target["script"]))
    return args


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build DhoniServer.exe and DhoniClient.exe with PyInstaller")
    ap.add_argument("--only", choices=sorted(TARGETS), help="build only this program")
    ap.add_argument("--dist", type=Path, default=ROOT / "dist", help="output folder (default: dist/)")
    ap.add_argument("--work", type=Path, default=ROOT / "build", help="temporary build folder (default: build/)")
    ap.add_argument("--onedir", action="store_true", help="build a folder per program instead of one .exe")
    ap.add_argument("--client-console", action="store_true", help=argparse.SUPPRESS)  # legacy flag, now always enabled
    args = ap.parse_args(argv)

    if importlib.util.find_spec("PyInstaller") is None:
        print(MISSING.format(exe=sys.executable))
        return 2
    import PyInstaller  # noqa: F401  (only for the version number)
    if not (ROOT / "data" / "game_data.json").exists():
        print(f"error: {ROOT / 'data' / 'game_data.json'} is missing")
        return 1

    dist, work = args.dist.resolve(), args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    print(f"PyInstaller {PyInstaller.__version__} on Python {sys.version.split()[0]}")
    print(f"output -> {dist}\n")

    built = []
    for key in [args.only] if args.only else ["server", "client"]:
        target = TARGETS[key]
        cmd = pyinstaller_args(target, dist, work, args.onedir)
        print(f"=== building {target['name']} from {target['script']} ===")
        t0 = time.monotonic()
        res = subprocess.run(cmd, cwd=ROOT)
        if res.returncode != 0:
            print(f"\nFAILED: PyInstaller exit code {res.returncode} while building {target['name']}")
            return 1
        exe = dist / (target["name"] if args.onedir else "") / (target["name"] + (".exe" if os.name == "nt" else ""))
        size = exe.stat().st_size / 1e6 if exe.exists() else 0
        built.append(f"  {exe}  ({size:.1f} MB, {time.monotonic() - t0:.0f} s)")

    print("\nBuilt:")
    print("\n".join(built))
    print("\nTry it:  DhoniServer.exe --port 5050   then start DhoniClient.exe on each laptop.\n"
          "logs\\, saves\\ and sessions\\ are created next to the .exe. Windows SmartScreen may warn\n"
          "about an unknown publisher (the exe is not code-signed): More info -> Run anyway.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
