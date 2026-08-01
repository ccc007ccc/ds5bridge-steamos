from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ds5bridge_steamos.download import _download, _tls_context
from ds5bridge_steamos.errors import PluginError


class TlsContextTests(unittest.TestCase):
    def test_explicitly_loads_a_trusted_system_ca_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary) / "ca-bundle.pem"
            bundle.write_text("test certificate bundle", encoding="utf-8")
            bundle.chmod(0o444)
            context = MagicMock()
            with patch(
                "ds5bridge_steamos.download.ssl.create_default_context",
                return_value=context,
            ) as create_context:
                result = _tls_context((bundle,), trusted_uid=os.getuid())

            self.assertIs(result, context)
            create_context.assert_called_once_with(cafile=str(bundle.resolve()))

    def test_rejects_a_writable_ca_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary) / "ca-bundle.pem"
            bundle.write_text("test certificate bundle", encoding="utf-8")
            bundle.chmod(0o664)
            with self.assertRaisesRegex(PluginError, "CA 证书文件不可信"):
                _tls_context((bundle,), trusted_uid=os.getuid())


class DownloadTests(unittest.TestCase):
    def test_download_uses_the_explicit_tls_context(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "builder.tar.zst"
            context = MagicMock()
            response = MagicMock()
            response.status = 200
            response.read.side_effect = [b"x", b""]
            with (
                patch("ds5bridge_steamos.download._tls_context", return_value=context),
                patch(
                    "ds5bridge_steamos.download.urllib.request.urlopen",
                    return_value=response,
                ) as open_url,
            ):
                _download("https://example.invalid/builder", destination, 1, lambda *_: None)

            self.assertEqual((Path(temporary) / ".builder.tar.zst.part").read_bytes(), b"x")
            self.assertIs(open_url.call_args.kwargs["context"], context)


if __name__ == "__main__":
    unittest.main()
