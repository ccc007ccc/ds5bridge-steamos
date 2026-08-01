from __future__ import annotations

import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from ds5bridge_steamos.archive import extract_fixed_tar
from ds5bridge_steamos.errors import PluginError


class ArchiveTests(unittest.TestCase):
    def test_fixed_tar_extracts_only_the_exact_attachment_set(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path = root / "artifact.tar"
            with tarfile.open(archive_path, "w") as archive:
                for name, value in (("one", b"1"), ("two", b"22")):
                    info = tarfile.TarInfo(name)
                    info.size = len(value)
                    archive.addfile(info, io.BytesIO(value))
            output = root / "output"
            extract_fixed_tar(archive_path, output, {"one", "two"}, maximum_bytes=10)
            self.assertEqual((output / "two").read_bytes(), b"22")

    def test_fixed_tar_rejects_links(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path = root / "artifact.tar"
            with tarfile.open(archive_path, "w") as archive:
                info = tarfile.TarInfo("one")
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                archive.addfile(info)
            with self.assertRaises(PluginError):
                extract_fixed_tar(archive_path, root / "output", {"one"}, maximum_bytes=10)


if __name__ == "__main__":
    unittest.main()
