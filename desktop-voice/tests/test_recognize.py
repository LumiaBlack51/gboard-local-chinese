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
