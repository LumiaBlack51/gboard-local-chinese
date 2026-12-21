"""Small offline tests of static weight sharing. No accelerator or model files."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

dependencies = ('numpy', 'openvino', 'kaldi_native_fbank', 'onnxruntime')


@unittest.skipUnless(all(importlib.util.find_spec(m) for m in dependencies), 'Use the voice venv')
class CompactTest(unittest.TestCase):
    def test_offsets_and_per_channel_codes(self):
        import numpy as np
        import openvino as ov
        from openvino import opset13 as op
        from qwen_compact import compact, save_shared

        codes = np.arange(128 * 4, dtype=np.uint8).reshape(128, 4)
        zeros = np.array([130, 128, 127, 126], dtype=np.uint8)
        scales = np.array([1/8, 1/16, 1/32, 1/64], dtype=np.float32)
        weights = list(map(op.constant, (codes, zeros, scales)))

        def graph(size):
            x = op.parameter([size, 128], np.float16)
            out = compact(x, weights, 1, 4)
            return ov.Model([op.add(out, op.constant(np.float16(size)))], [x])

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            save_shared(cache, 'common', [('one', graph(1)), ('three', graph(3))])
            self.assertTrue((cache / 'one.bin').samefile(cache / 'three.bin'))
            self.assertLess((cache / 'common.bin').stat().st_size, 2 * 128 * 3)
            core = ov.Core()
            for name, size in [('one', 1), ('three', 3)]:
                model = core.compile_model(str(cache / (name + '.xml')), 'CPU',
                                           {'INFERENCE_NUM_THREADS': 1, 'INFERENCE_PRECISION_HINT': 'f32'})
                x = np.eye(size, 128, dtype=np.float16)
                want = x @ ((codes.astype(np.float32) - zeros) * scales)[:, 1:] + size
                np.testing.assert_array_equal(model([x])[0], want)


if __name__ == '__main__':
    unittest.main()
