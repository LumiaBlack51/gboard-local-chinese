"""Only public test WAVs, generated silence or mocked pipes. Never open a microphone."""
from contextlib import nullcontext
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from worker import recognize as voice
from worker import text_policy as text

REAL_MODELS = unittest.skipUnless(
    (voice.MODELS / "mixed.wav").exists() and importlib.util.find_spec("sherpa_onnx"),
    "Run worker/install.sh and use the voice venv to test real models",
)


class TextPolicyTests(unittest.TestCase):
    def test_only_insert_punctuation(self):
        for source, suggested, expected in [
            ("我买了苹果香蕉和橘子", "我买了苹果、香蕉和橘子。", "我买了苹果、香蕉和橘子。"),
            ("WHEN YOU ARRIVE PLEASE CALL ME", "when you arrive，please call me。", "WHEN YOU ARRIVE, PLEASE CALL ME."),
            ("不要取消订单", "要取消订单。", "不要取消订单"),
            ("订单B27", "订单B72。", "订单B27"),
            ("订单B27", "订单B，27。", "订单B27"),
            ("GPU测试", "G，PU测试。", "GPU测试"),
            ("中文 GPU 测试", "中文GPU，测试。", "中文 GPU， 测试。"),
            ("你好世界", "你好，，世界。", "你好世界"),
            ("你好世界", "，你好世界。", "你好世界"),
            ("你好世界", None, "你好世界"),
        ]:
            with self.subTest(source=source, suggested=suggested):
                self.assertEqual(text.insertions_only(source, suggested), expected)

    def test_protect_identifiers_and_existing_marks(self):
        for value in ("https://example.com", "a@example.com", "15:30", "3.14", "B27"):
            with self.subTest(value=value):
                self.assertEqual(text.finish(text.punctuate(value, self.fail)), value)
        self.assertEqual(text.punctuate("明天开会，今天准备", lambda s: s + "。"), "明天开会，今天准备。")
        self.assertEqual(text.punctuate("明天开会", lambda s: 1 / 0), "明天开会")

    def test_case_and_question_fallback(self):
        self.assertEqual(text.sentence_case("我 的 GPU 订单B27"), "我的 GPU 订单B27")
        self.assertEqual(text.sentence_case("SHE IS HERE. I WILL CALL ON FRIDAY."), "She is here. I will call on Friday.")
        self.assertEqual(text.sentence_case("我用 OpenVINO 和 GitHub"), "我用 OpenVINO 和 GitHub")
        self.assertEqual(text.finish("明天开会吗"), "明天开会吗？")
        self.assertEqual(text.finish("Can you send the report"), "Can you send the report?")
        self.assertEqual(text.finish("你好！"), "你好！")


@patch.dict(os.environ, GBOARD_VOICE_BACKEND="qwen")
class DecoderRetryTests(unittest.TestCase):
    def setUp(self):
        self.ctl = voice.Control()
        self.events = []
        self.audio = [bytes([i, 0]) * 1600 for i in range(50, 55)]
        self.enterContext(patch.object(voice, 'RETRY_DELAYS', (0, 0)))

    def recording(self):
        for chunk in self.audio:
            self.ctl.meter.feed(chunk)
            yield chunk
        self.ctl.stop()

    def run_live(self, qwen, **kwargs):
        with patch.object(voice, '_audio', return_value=nullcontext(self.recording())) as capture, \
                patch.object(voice, '_qwen', side_effect=qwen):
            try:
                return voice.run(control=self.ctl, on_retry=self.events.append, **kwargs)
            finally:
                capture.assert_called_once()

    def test_replay_prefix_and_continue_without_metering_twice(self):
        def decode(chunks, *_):
            if not self.events:
                self.assertEqual(next(chunks), self.audio[0])
                raise RuntimeError('private exception message')
            self.assertEqual(list(chunks), self.audio)
            return '恢复成功'

        self.assertEqual(self.run_live(decode), '恢复成功')
        self.assertEqual(self.events, [1])
        report = self.ctl.meter.report()
        self.assertEqual(report['audio_ms'], 500)
        self.assertEqual(report['decoder_retries'], 1)
        self.assertEqual(report['decoder_error'], 'RuntimeError')
        self.assertNotIn('private', str(report))

    def test_retry_after_stop_then_cpu_only(self):
        def fail(chunks, *_):
            self.assertEqual(list(chunks), self.audio)
            self.assertTrue(self.ctl.stopped.is_set())
            raise OSError()

        def cpu(chunks, control, partial, words, backup, **options):
            self.assertTrue(options['cpu_only'])
            self.assertFalse(words)
            self.assertEqual(list(chunks), self.audio)
            return '成功', None

        with patch.object(voice, '_decode', side_effect=cpu), patch.object(voice, '_open_npu') as npu:
            self.assertEqual(self.run_live(fail, on_alternative=self.fail), '成功。')
            npu.assert_not_called()
        self.assertEqual(self.events, [1, 2])

    def test_persistent_fault_stops_after_two_retries(self):
        self.ctl.meter.feed(self.audio[0])
        with patch.object(voice, '_decode', side_effect=RuntimeError), \
                self.assertRaisesRegex(voice.VoiceError, '自动重试后'):
            self.run_live(RuntimeError)
        self.assertEqual(self.events, [1, 2])
        self.assertEqual(self.ctl.meter.result, 'decoder_error')

    def test_weak_cpu_recovery_still_requires_confirmation(self):
        self.ctl.meter.feed(b'\x10\x00' * 16000)
        with patch.object(voice, '_decode', return_value=('可能的识别结果', None)):
            self.run_live(RuntimeError)
        self.assertTrue(self.ctl.meter.confirm)
        self.assertEqual(self.events, [1, 2])

    def test_cancel_during_backoff(self):
        def cancel(attempt):
            self.events.append(attempt)
            self.ctl.cancel()

        self.ctl.meter.feed(self.audio[0])
        with patch.object(voice, '_audio', return_value=nullcontext(iter(()))), \
                patch.object(voice, '_qwen', side_effect=RuntimeError) as decoder, \
                self.assertRaises(voice.Cancelled):
            voice.run(control=self.ctl, on_retry=cancel)
        self.assertEqual(self.events, [1])
        decoder.assert_called_once()

    def test_never_replay_truncated_audio_or_retry_input_errors(self):
        def fail(chunks, *_):
            list(chunks)
            raise RuntimeError()

        with patch.object(voice, 'MAX_BYTES', voice.CHUNK), self.assertRaises(voice.VoiceError):
            self.run_live(fail)
        self.assertFalse(self.events)
        with self.assertRaisesRegex(voice.VoiceError, '静音'):
            self.run_live(voice.VoiceError('静音'))
        self.assertFalse(self.events)


@patch.object(voice.subprocess, "Popen")
class WorkerTests(unittest.TestCase):
    def test_no_microphone_before_start(self, popen):
        ctl = voice.Control()
        ctl.cancel()
        with self.assertRaises(voice.Cancelled):
            voice.run(control=ctl)
        with self.assertRaises(voice.VoiceError):
            voice.run(wav="/does/not/exist.wav")
        with self.assertRaises(voice.VoiceError):
            voice.run(wav="")
        popen.assert_not_called()

    def test_invalid_wave(self, popen):
        with tempfile.TemporaryDirectory() as temp:
            name = Path(temp) / "wrong-rate.wav"
            with wave.open(str(name), "wb") as f:
                f.setparams((1, 2, 8000, 0, "NONE", ""))
                f.writeframes(bytes(16000))
            with self.assertRaisesRegex(voice.VoiceError, "16 kHz"):
                voice.run(wav=name)
        popen.assert_not_called()

    def test_early_stop_drains_pipe(self, popen):
        rd, wr = os.pipe()
        process = popen.return_value
        process.poll.return_value = None
        process.stdout = os.fdopen(rd, "rb", buffering=0)
        ctl = voice.Control()
        with os.fdopen(wr, "wb", buffering=0) as source:
            with voice._audio(None, ctl) as chunks:
                source.write(b"\1\2\1\2\3")
                self.assertEqual(next(chunks), b"\1\2")
                source.write(b"\4\3\4\5\6\5\6")
                ctl.stop()
                source.close()
                self.assertEqual(b"".join(chunks), b"\3\4\5\6")
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        self.assertTrue(process.stdout.closed)

    def test_stereo_mics(self, popen):
        from array import array
        for left, right, expected in ((0, 510, 510), (640, 0, 640),
                                       (1024, -1024, 1024), (230, 240, 235)):
            stereo = array("h", (left, right) * 512).tobytes()
            self.assertEqual(voice._mono(stereo), array("h", [expected] * 512).tobytes())
        popen.assert_not_called()

    def test_cancel_stops_recording(self, popen):
        rd, wr = os.pipe()
        process = popen.return_value
        process.poll.return_value = None
        process.stdout = os.fdopen(rd, "rb", buffering=0)
        ctl = voice.Control()
        with os.fdopen(wr, "wb", buffering=0):
            with voice._audio(None, ctl):
                ctl.cancel()
        process.terminate.assert_called_once()
        self.assertTrue(process.stdout.closed)

    def test_filter_hotwords(self, popen):
        with tempfile.TemporaryDirectory() as temp, patch.object(voice, "MODELS", Path(temp)):
            (Path(temp) / "tokens.txt").write_text("北 1\n京 2\n语 3\n音 4\n")
            words = iter(["北京", "北京", "AI", "未知", "混合AI", "语音", "京", "北/京"])
            self.assertEqual(voice._phrases(words), "北京/语音")
        popen.assert_not_called()

    def test_npu_failure_keeps_cpu_and_cancellation_suppresses_submission(self, popen):
        npu = MagicMock()
        npu.transcribe.side_effect = RuntimeError("timeout")
        choices = []
        with patch.object(voice, "_open_npu", return_value=npu), patch.object(voice, "_wav", return_value=[]), \
                patch.object(voice, "_decode", return_value=("HELLO THERE", None)):
            self.assertEqual(voice.run(wav="test.wav", on_alternative=choices.append), "Hello there.")
            npu.close.assert_called_once()
            ctl = voice.Control()
            npu.transcribe.side_effect = lambda pcm: ctl.cancel()
            with self.assertRaises(voice.Cancelled):
                voice.run(wav="test.wav", control=ctl, on_alternative=choices.append)
        self.assertFalse(choices)
        popen.assert_not_called()

    def test_npu_only_offers_distinct_complete_utterances(self, popen):
        npu = MagicMock()
        with patch.object(voice, "_open_npu", return_value=npu) as start, \
                patch.object(voice, "_wav", return_value=[]), \
                patch.object(voice, "_decode", return_value=("订单B27明天送到", None)):
            self.assertEqual(voice.run(wav="test.wav"), "订单B27明天送到。")
            start.assert_not_called()
            for proposed, expected in (
                    ("  订单B27今\n天送到  ", ["订单B27今天送到。"]),
                    ("订单B27，明天送到！", []),
                    ("订单B72今天送到。", []),
                    ("订单A27今天送到。", []),
                    ("订单今天送到。", []),
                    ("订单B27今天送到两份。", []),
                    ("", [])):
                with self.subTest(proposed=proposed):
                    npu.transcribe.return_value = proposed
                    choices = []
                    result = voice.run(wav="test.wav", on_alternative=choices.append)
                    self.assertEqual(result, "订单B27明天送到。")
                    self.assertEqual(choices, expected)
        popen.assert_not_called()

    def test_npu_protects_numbers_and_skips_case_only_changes(self, popen):
        npu = MagicMock()
        for primary, proposed in (("请加 1.5mg。", "换为 15mg。"), ("余额 -20。", "已到账 20。"),
                                  ("Please send two", "Please use three"), ("今天下午三点", "明天下午五点"),
                                  ("Use OpenVINO.", "USE OPEN VINO!")):
            with self.subTest(primary=primary):
                npu.transcribe.return_value = proposed
                self.assertIsNone(voice._alternative(npu, b"\1\2", primary, None))
        popen.assert_not_called()

    @REAL_MODELS
    def test_manual_stop_across_initial_and_between_phrase_silence(self, popen):
        sample = list(voice._wav(voice.MODELS / "mixed.wav"))
        for tap, gap in ((False, 22), (True, 10), (True, 1250)):
            ctrl = voice.Control()
            if tap:
                ctrl.tap()
            def recording():
                yield from [bytes(voice.CHUNK)] * 80
                self.assertFalse(ctrl.stopped.is_set())
                yield from sample
                yield from [bytes(voice.CHUNK)] * gap
                self.assertFalse(ctrl.stopped.is_set())
                yield from sample
                yield from [bytes(voice.CHUNK)] * 20
                self.assertFalse(ctrl.stopped.is_set())
                ctrl.stop()
            with self.subTest(tap=tap, gap=gap), \
                    patch.object(voice, "_audio", return_value=nullcontext(recording())), \
                    patch.dict(os.environ, {"GBOARD_VOICE_AUTO_STOP": "1", "GBOARD_VOICE_BACKEND": "cpu"}):
                self.assertEqual(voice.run(control=ctrl).count("第一种"), 2)
            self.assertEqual(ctrl.long_form, gap > 300)
        popen.assert_not_called()

    @REAL_MODELS
    def test_empty_tap_waits_for_manual_stop(self, popen):
        ctrl = voice.Control()
        ctrl.tap()
        def quiet():
            for _ in range(1210):
                block = bytes(voice.CHUNK)
                ctrl.meter.feed(block)
                yield block
            self.assertFalse(ctrl.stopped.is_set())
            ctrl.stop()
        with patch.object(voice, "_audio", return_value=nullcontext(quiet())):
            with self.assertRaisesRegex(voice.VoiceError, "静音"):
                voice.run(control=ctrl)
        self.assertEqual(ctrl.meter.duration_ms, 121000)
        popen.assert_not_called()

    @REAL_MODELS
    def test_cancelling_between_phrases_discards_everything(self, popen):
        ctrl = voice.Control()
        ctrl.tap()
        def recording():
            yield from voice._wav(voice.MODELS / "mixed.wav")
            yield from [bytes(voice.CHUNK)] * 25
            ctrl.cancel()
            yield bytes(voice.CHUNK)
        with patch.object(voice, "_audio", return_value=nullcontext(recording())):
            with self.assertRaises(voice.Cancelled):
                voice.run(control=ctrl)
        popen.assert_not_called()

    @REAL_MODELS
    def test_official_bilingual_sample(self, popen):
        with patch.dict(os.environ, {"GBOARD_VOICE_BACKEND": "cpu"}):
            partials = []
            result = voice.run(wav=voice.MODELS / "mixed.wav", on_partial=partials.append,
                               hotwords=iter(("第一种", "第二种")))
            self.assertGreater(len(partials), 1)
            self.assertIn("第一种", result)
            self.assertIn("always", result.lower())
            self.assertIn("。", result[:-1])
            self.assertTrue(result.endswith("？"))
            ctl = voice.Control()
            with self.assertRaises(voice.Cancelled):
                voice.run(wav=voice.MODELS / "mixed.wav", on_partial=lambda _: ctl.cancel(), control=ctl)
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
