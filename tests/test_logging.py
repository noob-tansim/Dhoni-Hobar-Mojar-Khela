"""Check the live console requirement across source and packaged entry points."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from common import describe, make_msg
from tools.build_exe import ROOT, TARGETS, pyinstaller_args


class LoggingTest(unittest.TestCase):
    def test_every_windows_target_includes_console(self):
        for target in TARGETS.values():
            args = pyinstaller_args(target, Path("dist"), Path("build"), False)
            self.assertIn("--console", args)
            self.assertNotIn("--windowed", args)
        self.assertNotIn("pythonw", (ROOT / "demo_local.bat").read_text().lower())

    def test_live_console_has_timestamps_and_roles(self):
        # Run in a subprocess so logging shutdown drains its own queue.
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import common, sys
from pathlib import Path
common.LOG_DIR = Path(sys.argv[1])
for role in ('SERVER', 'CLIENT'):
    common.make_logger(role).info('SEND -> example')
"""
            result = subprocess.run([sys.executable, "-c", script, tmp], cwd=ROOT, timeout=15,
                                    capture_output=True, text=True, check=True)
            for role in ("SERVER", "CLIENT"):
                self.assertRegex(result.stderr,
                                 r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} \| INFO +\| "
                                 + role + r" +\| SEND -> example")

    def test_summaries_show_progress_and_omit_credentials(self):
        hello = describe(make_msg("HELLO", 1, {"name": "Rima", "token": "private", "password": "secret"}))
        self.assertIn("name=Rima", hello)
        self.assertNotIn("private", hello)
        self.assertNotIn("secret", hello)
        state = describe(make_msg("STATE", 2, {"version": 5, "phase": "buy", "round": 2}))
        self.assertIn("version=5", state)
        self.assertIn("phase=buy", state)
        self.assertNotIn("\n", describe(make_msg("CHAT", 3, {"text": "hi\nthere"})))
