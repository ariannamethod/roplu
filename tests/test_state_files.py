import os
from pathlib import Path
import tempfile
import unittest
from roplu.state.db import Database


class StateFiles(unittest.TestCase):
    def test_private_database_even_in_existing_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp))
            self.assertEqual(db.path.stat().st_mode & 0o077, 0)

    def test_existing_links_are_preserved_untouched(self):
        for link in (os.link, os.symlink):
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                f = base / "standalone"
                f.touch()
                link(f, base / "state.sqlite3")
                with self.assertRaises(ValueError):
                    Database(base)
                self.assertEqual(f.read_bytes(), b"")
