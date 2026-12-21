"""Offline checks for the streaming adapter. Never start a recording process.

Run python -B -m unittest zipformer.test_stream from desktop-voice. By default
use models/mixed.wav. GBOARD_ZIPFORMER_SAMPLES may point at the pinned mobile
archive's test_wavs directory. For real hardware checks supply both
GBOARD_ZIPFORMER_TEST_MODEL and GBOARD_ZIPFORMER_TEST_CACHE.
"""
import os
from pathlib import Path
import tempfile
import unittest

import numpy as np
import sherpa_onnx as sherpa

from worker import recognize
from . import dequantize, stream


MODELS = recognize.MODELS
HOTWORDS = ("第一种", "第二种", "中英文", "雾凇拼音")
SAMPLES = {
    "0.wav": "7d93384ca14702cc584a7a33fe2fed92e89e708549161cb12ea38c916882103b",
    "1.wav": "8bfb42c963e623ebab31b81ff4404867d07d3102507c87ac14577c4c61663b8c",
    "2.wav": "20805bcc696b9b65f3357a2508a419d4f33b81006d47e1312e219b0fad934d1d",
    "3.wav": "5851e31f3e8e5f741635da9466e19fccfbabd117ebcdc92db242c92483aee064",
}


def fixtures():
    location = os.getenv("GBOARD_ZIPFORMER_SAMPLES")
    files = ([(Path(location) / name, checksum) for name, checksum in SAMPLES.items()]
             if location else [(MODELS / "mixed.wav", SAMPLES["1.wav"])])
    for path, checksum in files:
        if dequantize.digest(path) != checksum:
            raise ValueError("Unexpected test WAV")
        yield path


def timeline(pair, path):
    engine, state = pair
    frames = []

    def drain():
        while engine.is_ready(state):
            engine.decode_stream(state)
            frames.append((engine.get_result(state), engine.is_endpoint(state)))

    for data in recognize._wav(path):
        state.accept_waveform(16000, np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768)
        drain()
    state.accept_waveform(16000, np.zeros(8000, dtype=np.float32))
    state.input_finished()
    drain()
    return frames


class StreamingTests(unittest.TestCase):
    def test_context_scores_and_fallback(self):
        graph = stream._Bias("星桥/星语音/语音/OPEN", {1: "星", 2: "桥", 3: "语", 4: "音"})
        self.assertEqual(graph.advance((), 1), ((1,), 1.5))
        self.assertEqual(graph.advance((1,), 2), ((), 1.5))
        self.assertEqual(graph.advance((1,), 4), ((), -1.5))
        self.assertEqual(graph.advance((1,), 1), ((1,), 0.0))
        self.assertEqual(graph.advance((1, 3), 4), ((), 1.5))

    def test_invalid_model_does_not_replace_target(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "src.onnx"
            target = Path(folder) / "out.onnx"
            src.write_bytes(b"unverified")
            target.write_bytes(b"existing data")
            with self.assertRaises(ValueError):
                dequantize.convert(src, target)
            self.assertEqual(target.read_bytes(), b"existing data")
            with self.assertRaises(ValueError):
                dequantize.convert(src, src)

    def test_invalid_acoustic_output(self):
        class Broken:
            def initial_state(self):
                return {}

            def __call__(self, inputs):
                return {"encoder_out": np.full((1, 8, 512), np.nan)}

        engine, state = stream.create(MODELS, Broken())
        with self.assertRaises(ValueError):
            state.accept_waveform(8000, np.zeros(800, dtype=np.float32))
        state.accept_waveform(16000, np.zeros(8000, dtype=np.float32))
        with self.assertRaisesRegex(ValueError, "encoder output"):
            engine.decode_stream(state)

    def test_partial_results_and_endpoints_against_sherpa(self):
        encoder = stream.ReferenceEncoder(MODELS / "encoder.int8.onnx")
        for hotwords in ((), HOTWORDS):
            reference, _ = recognize._recognizer(sherpa, hotwords)
            phrases = recognize._phrases(hotwords)
            for path in fixtures():
                with self.subTest(wav=path.name, beam=bool(hotwords)):
                    expected = timeline((reference, reference.create_stream(hotwords=phrases)), path)
                    actual = timeline(stream.create(MODELS, encoder, phrases), path)
                    self.assertEqual(actual, expected)
                    self.assertGreater(len(actual), 1)
                    self.assertTrue(actual[-1][0])

    @unittest.skipUnless(os.getenv("GBOARD_ZIPFORMER_TEST_MODEL") and os.getenv("GBOARD_ZIPFORMER_TEST_CACHE"),
                         "Real NPU execution requires an explicit model and cache")
    def test_real_npu(self):
        from .encoder import Encoder
        encoder = Encoder(Path(os.environ["GBOARD_ZIPFORMER_TEST_MODEL"]),
                          cache_dir=Path(os.environ["GBOARD_ZIPFORMER_TEST_CACHE"]))
        self.assertTrue(all(device.startswith("NPU") for device in encoder.devices))
        reference, _ = recognize._recognizer(sherpa, HOTWORDS)
        for path in fixtures():
            with self.subTest(wav=path.name):
                state = reference.create_stream(hotwords=recognize._phrases(HOTWORDS))
                expected = timeline((reference, state), path)
                actual = timeline(stream.create(MODELS, encoder, HOTWORDS), path)
                self.assertEqual(len(actual), len(expected))
                self.assertEqual(actual[-1][0], expected[-1][0])
                self.assertTrue(actual[-1][0])


if __name__ == "__main__":
    unittest.main()
