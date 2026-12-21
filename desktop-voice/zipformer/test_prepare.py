"""Small archive fixtures for the offline installer. No NPU or network required."""

import hashlib
import io
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from zipformer import prepare


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.archive = self.root / "test.tar.bz2"

    def build(self, *, link=False):
        data = b"small test model"
        with tarfile.open(self.archive, "w:bz2") as package:
            package.addfile(tarfile.TarInfo("../ignored"))
            info = tarfile.TarInfo(prepare.MEMBER)
            if link:
                info.type = tarfile.SYMTYPE
                info.linkname = "/tmp/untrusted"
                package.addfile(info)
            else:
                info.size = len(data)
                package.addfile(info, io.BytesIO(data))
        self.enterContext(patch.multiple(
            prepare, ARCHIVE_SIZE=self.archive.stat().st_size,
            ARCHIVE_SHA256=hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            ENCODER_SIZE=len(data), ENCODER_SHA256=hashlib.sha256(data).hexdigest()))
        return data

    def test_offline_install_extracts_only_the_verified_member(self):
        data = self.build()
        cache = self.root / "cache"
        with patch("npu.fetch_model.transfer") as transfer, patch.object(prepare, "prepare") as compile_model, \
                patch.object(prepare, "load_prepared") as load:
            compile_model.side_effect = lambda source, directory: (source.read_bytes(), directory)
            self.assertEqual(prepare.install(cache, archive=self.archive), (data, cache))
            transfer.assert_not_called()
            load.assert_called_once_with(cache)
        self.assertEqual(list(self.root.iterdir()), [self.archive])

    def test_never_follow_archive_links(self):
        self.build(link=True)
        with self.assertRaises(ValueError):
            prepare._extract(self.archive, self.root / "out")
        self.assertFalse((self.root / "out").exists())

    def test_checksum_failure_never_touches_cache(self):
        self.build()
        data = self.archive.read_bytes()
        self.archive.write_bytes(bytes([data[0] ^ 1]) + data[1:])
        with patch.object(prepare, "prepare") as compile_model:
            with self.assertRaises(ValueError):
                prepare.install(self.root / "cache", archive=self.archive)
            compile_model.assert_not_called()

    def test_download_must_be_explicit(self):
        with patch("npu.fetch_model.transfer") as transfer:
            with self.assertRaises(ValueError):
                prepare.install(self.root / "cache")
            transfer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
