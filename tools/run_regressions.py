"""Verbose full-suite runner with periodic stack diagnostics for long runs."""
from pathlib import Path
import faulthandler
import os
import tempfile
from unittest.mock import patch
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
class IsolatedResult(unittest.TextTestResult):
    """No session prompt, printer choices or real order state from another test."""
    def startTest(self, test):
        self.profile = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.environment = patch.dict(os.environ, OTTISK_PHOTO_PREFERENCES=str(Path(self.profile.name)/'prefs.json'))
        self.environment.start()
        os.environ.pop('OTTISK_PHOTO_SESSION', None)
        super().startTest(test)

    def stopTest(self, test):
        try:
            super().stopTest(test)
        finally:
            self.environment.stop()
            self.profile.cleanup()


if __name__=='__main__':
    faulthandler.enable()
    faulthandler.dump_traceback_later(600,repeat=True)
    try:
        suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'),top_level_dir=str(ROOT))
        result=unittest.TextTestRunner(verbosity=2, resultclass=IsolatedResult).run(suite)
    finally:faulthandler.cancel_dump_traceback_later()
    raise SystemExit(0 if result.wasSuccessful() else 1)
