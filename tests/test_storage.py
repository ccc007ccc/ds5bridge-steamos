from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.storage import atomic_write_json, read_json, remove_owned_tree


class StorageTests(unittest.TestCase):
    def test_atomic_json_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            atomic_write_json(path, {"schema": 1, "value": "ok"})
            self.assertEqual(read_json(path)["value"], "ok")

    def test_owned_tree_rejects_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "owned"
            target.mkdir()
            os.symlink(root / "outside", target / "link")
            with self.assertRaises(PluginError):
                remove_owned_tree(root, target)

    def test_owned_tree_removes_regular_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "owned"
            target.mkdir()
            (target / "file").write_text("owned", encoding="utf-8")
            remove_owned_tree(root, target)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
