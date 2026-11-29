"""Verbose full-suite runner with periodic stack diagnostics for long runs."""
from pathlib import Path
import faulthandler
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
if __name__=='__main__':
    faulthandler.enable()
    faulthandler.dump_traceback_later(180,repeat=True)
    try:
        suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'),top_level_dir=str(ROOT))
        result=unittest.TextTestRunner(verbosity=2).run(suite)
    finally:faulthandler.cancel_dump_traceback_later()
    raise SystemExit(0 if result.wasSuccessful() else 1)
