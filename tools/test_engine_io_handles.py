#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression test ensuring engine modules always close file handles via context managers."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent.parent


class TestEngineIoHandles(unittest.TestCase):
    def test_no_inline_io_open_leaks(self):
        pat = re.compile(r"io\.open\([^)]*\)\s*\.(?:write|read)\(|json\.load\(\s*io\.open\(")
        for rel in ("engine/aps_schedule.py", "engine/worker_sheet.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(pat.search(src), f"Found unclosed inline io.open in {rel}")


if __name__ == "__main__":
    unittest.main()
