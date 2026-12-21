"""Exercise NPU start and mid-stream failures without audio devices."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from unittest import TestCase
import os
import importlib.util

from worker import recognize as voice
from worker import lex_cache, adaptive
from worker.vocabulary import update


class LexiconCacheTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'vocab'
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, {'XDG_RUNTIME_DIR': tmp.name}))
        self.cloud = self.root / 'cloud-phrases.tsv'
        self.cloud.write_text('MyASR\tmyasr\t29\n')

    def load(self):
        results = []
        lex_cache.prepare(self.root, results.append)
        return results[-1]

    def test_warm_and_refresh(self):
        self.assertEqual(self.load().review('my asr').default, 'MyASR')
        cache = lex_cache._cache_file()
        self.assertTrue(cache.exists())
        self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
        with patch.object(lex_cache.Lexicon, 'include_keyboard', side_effect=AssertionError):
            self.assertEqual(self.load().review('my asr').default, 'MyASR')
        self.cloud.write_text('MyAsr\tmyasr\t9\n')
        self.assertEqual(self.load().review('my asr').default, 'MyAsr')
        cache.write_bytes(b'broken')
        self.assertEqual(self.load().review('my asr').default, 'MyAsr')

    def test_contextual_aliases_and_keyboard(self):
        update(self.root, [('ItemAPI', 'itemapi', 'item app', 2)])
        raw = '请检查 springo 的配置。'
        fixed = raw.replace('springo','SpringIO')
        for count in range(3):
            if count:
                adaptive.learn(self.root, raw, fixed)
            cached = self.load()
            self.assertEqual(cached.review('item app').default, 'ItemAPI')
            self.assertEqual(cached.review(raw).default, fixed if count == 2 else raw)
        self.load().review(raw).feedback(self.root, 'original')
        self.assertEqual(self.load().review(raw).default, raw)
        folder = self.root / 'selection-learning'
        folder.mkdir()
        self.load()
        (folder / 'tmp').write_text('语音\tyuyin\t3\t1000\n')
        (folder / 'tmp').replace(folder / 'yuyin.tsv')
        self.assertIn('语音', self.load().hotwords())


class AcousticTests(TestCase):
    def setUp(self):
        if not all(importlib.util.find_spec(x) for x in ('sherpa_onnx', 'numpy')):
            self.skipTest('Run in voice venv')
        if not (voice.MODELS / 'mixed.wav').exists():
            self.skipTest('Needs installed model and public sample')
        self.enterContext(patch.dict(os.environ, {'GBOARD_VOICE_ENCODER':'npu'}))

    def test_missing_blob_falls_back(self):
        ctl = voice.Control()
        with patch('worker.acoustic.open_encoder', side_effect=RuntimeError):
            value = voice.run(voice.MODELS/'mixed.wav', control=ctl)
            self.assertIn('always', value.lower())
            self.assertEqual(ctl.meter.encoder, 'fallback')

    def test_background_noise_does_not_force_cpu_between_phrases(self):
        if not importlib.util.find_spec('kaldi_native_fbank'):
            self.skipTest('Optional Zipformer stream dependencies')
        ctl = voice.Control()
        ctl.meter.strongest = 1000  # An earlier spoken phrase.
        with patch('worker.acoustic.open_encoder'), patch('zipformer.stream.create') as create, \
                patch('worker.acoustic.Acoustic._run') as run, \
                patch('worker.acoustic.Acoustic._replay', side_effect=AssertionError('unexpected CPU')):
            engine = create.return_value
            create.return_value = (engine, engine.create_stream())
            engine.is_endpoint.return_value = True
            # Four segments, each fed once and then flushed. The last two
            # empty results are rolling and final background noise.
            run.side_effect = ['第一段', '第一段', '', '', '第二段', '第二段', '', '']
            chunks = [b'\0\1', b'\x10\x00' * (voice.MAX_BYTES // 2), b'\0\1', b'\x01\x00']
            with patch.object(voice, '_punctuation', return_value=None):
                self.assertEqual(voice._decode(chunks, ctl, None, (), None)[0], '第一段第二段')

    def test_replay_even_after_partial(self):
        if not importlib.util.find_spec('kaldi_native_fbank'):
            self.skipTest('Optional Zipformer stream dependencies')
        from zipformer.stream import ReferenceEncoder
        reference = ReferenceEncoder(voice.MODELS/'encoder.int8.onnx')
        class Broken:
            calls = 0
            def initial_state(self):
                return reference.initial_state()
            def __call__(self, inputs):
                self.calls += 1
                if self.calls == 8:
                    raise RuntimeError('accelerator unavailable')
                return reference(inputs)
        mock = Broken()
        sample=voice.MODELS/'mixed.wav'
        words=('第一种', '第二种')
        with patch.dict(os.environ, {'GBOARD_VOICE_ENCODER':'cpu'}):
            expected = voice.run(sample, hotwords=words)
        ctl = voice.Control()
        with patch('worker.acoustic.open_encoder', return_value=mock):
            actual = voice.run(sample, control=ctl, hotwords=iter(words))
        self.assertEqual(mock.calls, 8)
        self.assertEqual(ctl.meter.encoder, 'fallback')
        self.assertEqual(expected, actual)
