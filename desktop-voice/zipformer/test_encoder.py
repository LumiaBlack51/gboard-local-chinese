"""The runtime loader never compiles, even when the on-disk cache is unusable."""

import hashlib
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from zipformer.encoder import Encoder, load_prepared, prepare


class CacheTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.cache = Path(temp) / "cache"
        self.path = Path(temp) / "source.onnx"
        self.path.write_bytes(b"source")
        self.core = Mock()
        self.core.get_property.side_effect = lambda device, name: "v1"
        fake = SimpleNamespace(Core=lambda: self.core, __version__="test")
        self.enterContext(patch.dict(sys.modules, openvino=fake))
        self.enterContext(patch.object(Encoder, "_bind", lambda self, model, device: setattr(self, "_model", model)))
        self.validate = self.enterContext(patch("zipformer.encoder._check_against_cpu", return_value=[0.999, 0.999]))
        self.core.compile_model.return_value.export_model.return_value = io.BytesIO(b"verified")

    def publish(self):
        metadata = prepare(self.path, self.cache)
        self.core.compile_model.assert_called_once()
        self.core.compile_model.reset_mock()
        return metadata

    def test_only_prepare_compiles_and_original_onnx_can_be_removed(self):
        metadata = self.publish()
        self.assertEqual(metadata["model_sha256"], hashlib.sha256(b"source").hexdigest())
        self.assertEqual(metadata["blob_sha256"], hashlib.sha256(b"verified").hexdigest())
        self.path.unlink()
        load_prepared(self.cache)
        self.core.import_model.assert_called_once_with(b"verified", "NPU")
        self.core.compile_model.assert_not_called()

    def test_missing_stale_or_corrupt_cache_never_recompiled(self):
        with self.assertRaises(RuntimeError):
            load_prepared(self.cache)
        meta = self.publish()
        manifest = self.cache / "metadata.json"
        for update in ({"format": 0}, {"runtime": {}}, {"cosine": [1, 0]}, {"bytes": 2}):
            manifest.write_text(json.dumps(dict(meta, **update)))
            with self.subTest(update=update), self.assertRaises(RuntimeError):
                load_prepared(self.cache)
        manifest.write_text(json.dumps(meta))
        (self.cache / "encoder.blob").write_bytes(b"unusable")
        with self.assertRaises(RuntimeError):
            load_prepared(self.cache)
        self.core.import_model.assert_not_called()
        self.core.compile_model.assert_not_called()

    def test_failed_preparation_preserves_previous_cache(self):
        self.publish()
        self.validate.side_effect = RuntimeError("invalid output")
        with self.assertRaises(RuntimeError):
            prepare(self.path, self.cache)
        self.core.compile_model.reset_mock()
        load_prepared(self.cache)
        self.core.import_model.assert_called_once_with(b"verified", "NPU")
        self.core.compile_model.assert_not_called()

    def test_driver_failure_never_recompiled(self):
        self.publish()
        self.core.import_model.side_effect = OSError("device unavailable")
        with self.assertRaises(RuntimeError):
            load_prepared(self.cache)
        self.core.compile_model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
