"""No hardware, network calls, actual models or microphone required."""

import hashlib
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

import npu
from npu import fetch_driver, fetch_model
from npu.__main__ import _sample


class NpuTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(os.environ, {
            "GBOARD_VOICE_HOME": str(self.root), "PYTHONPATH": str(self.root)
        }))
        self.enterContext(patch.object(sys, "path", [str(self.root), *sys.path]))
        self.devices = self.enterContext(patch("npu._devices", return_value=[{"read_write": True}]))
        self.events = []
        (self.root / "openvino.py").write_text("class Core: available_devices = ['NPU.0']\n")
        (self.root / "openvino_tokenizers.py").touch()
        (self.root / "openvino_genai.py").write_text("""
import os
class WhisperPipeline:
    def __init__(self, directory, device, CACHE_DIR):
        assert device == 'NPU' and os.path.isdir(CACHE_DIR)
        assert os.environ['OPENVINO_TELEMETRY_OPTOUT'] == '1'
        print('native log should not be inserted')
    def generate(self, samples, task, return_timestamps):
        assert task == 'transcribe' and not return_timestamps
        assert samples == [-1, 0, 32767 / 32768]
        class Result:
            texts = ['  你好 OpenVINO  ']
        return Result()
""")
        self.model = npu.model_path()
        self.model.mkdir(parents=True)
        for name in npu.REQUIRED_FILES:
            (self.model / name).write_text("{}")
        (self.model / "generation_config.json").write_text(json.dumps(
            {"is_multilingual": True, "lang_to_id": {"<|zh|>": 1, "<|en|>": 2}}
        ))

    def test_no_spawn_when_unavailable(self):
        self.devices.return_value = [{"read_write": False}]
        reasons = []
        with patch("subprocess.Popen") as spawn:
            self.assertIsNone(npu.try_open(on_fallback=reasons.append, on_status=self.events.append))
            self.assertEqual(self.events, ["unavailable"])
            self.assertIn("读写权限", reasons[-1])
            self.devices.return_value = []
            self.assertIsNone(npu.try_open(on_fallback=reasons.append))
            self.assertIn("未发现", reasons[-1])
            self.devices.return_value = [{"read_write": True}]
            with patch("importlib.util.find_spec", return_value=None):
                self.assertIsNone(npu.try_open(on_fallback=reasons.append))
                self.assertIn("openvino_genai", reasons[-1])
            (self.model / "generation_config.json").write_text('{"is_multilingual": false}')
            self.assertIsNone(npu.try_open(on_fallback=reasons.append))
            self.assertIn("多语", reasons[-1])
            (self.model / "openvino_decoder_model.bin").unlink()
            self.assertIsNone(npu.try_open(on_fallback=reasons.append))
            self.assertIn("不完整", reasons[-1])
            spawn.assert_not_called()

    def session(self):
        session = npu.try_open(on_status=self.events.append)
        self.assertIsNotNone(session)
        self.addCleanup(self.assert_reaped, session._worker)
        self.addCleanup(session.close)
        return session

    def assert_reaped(self, process):
        # Do not wait() or poll() here. The module must collect its own child.
        deadline = time.monotonic() + 1.5
        while process.returncode is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(process.returncode)
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)

    def test_real_pipe_with_fake_runtime(self):
        session = self.session()
        process = session._worker
        self.assertEqual("你好 OpenVINO", session.transcribe(b"\x00\x80\x00\x00\xff\x7f"))
        self.assertEqual(self.events, ["started", "ok"])
        self.assert_reaped(process)
        self.assertEqual(process.returncode, 0)
        with self.assertRaises(npu.NpuUnavailable):
            session.transcribe(b"\x01\x00")
        session.close()

    def test_driver_failure(self):
        (self.root / "openvino.py").write_text("class Core: available_devices = ['CPU']\n")
        with self.assertRaises(npu.NpuUnavailable):
            self.session().transcribe(b"\x00\x80" * 30000)
        self.assertEqual(self.events, ["started", "failed"])

    def test_result_precedes_hung_teardown(self):
        # The dedicated response pipe is closed before interpreter finalization.
        with (self.root / "openvino_genai.py").open("a") as runtime:
            runtime.write("\nimport atexit, time\natexit.register(time.sleep, 60)\n")
        session = self.session()
        process = session._worker
        self.assertEqual(session.transcribe(b"\x00\x80\x00\x00\xff\x7f"), "你好 OpenVINO")
        self.assertEqual(self.events, ["started", "ok"])
        self.assertIsNone(process.returncode)
        self.assert_reaped(process)
        self.assertLess(process.returncode, 0)

    def test_invalid_or_incomplete_response_does_not_publish_text(self):
        for data in (b'"unterminated', b'""', b'null', b'"bad\\u0000text"', b'{}'):
            with self.subTest(data=data), patch.object(npu, "_exchange", return_value=data):
                with self.assertRaises(npu.NpuUnavailable):
                    self.session().transcribe(b"\x01\x00")
                self.assertEqual(self.events[-1], "failed")

    def test_close_during_blocked_write(self):
        (self.root / "openvino.py").write_text("import time\ntime.sleep(60)\n")
        session = self.session()
        entered = threading.Event()
        exchange = npu._exchange
        def exchange_started(*args):
            entered.set()
            return exchange(*args)
        with patch.object(npu, "_exchange", side_effect=exchange_started):
            thread = threading.Thread(target=lambda: (entered.wait(1), session.close()))
            thread.start()
            with self.assertRaises(npu.NpuUnavailable):
                session.transcribe(b"\x01\x00" * 480000)
            thread.join(1)
        self.assertEqual(self.events, ["started", "cancelled"])

    def test_private_driver_environment_and_verification(self):
        directory = npu.driver_path()
        directory.mkdir()
        with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/example"}):
            env = npu.worker_env()
            self.assertEqual(env["LD_LIBRARY_PATH"], str(directory) + ":/example")
            self.assertEqual(os.environ["LD_LIBRARY_PATH"], "/example")
            self.assertEqual(env["OPENVINO_TELEMETRY_OPTOUT"], "1")
            with patch.dict(os.environ, env):
                self.assertEqual(npu.worker_env(), env)
        source = b"test"
        (directory / "fixture.so").write_bytes(source)
        (directory / "fixture.so.1").symlink_to("fixture.so")
        files = {"fixture.so": hashlib.sha256(source).hexdigest()}
        with patch.object(fetch_driver, "LIBRARIES", files), \
                patch.object(fetch_driver, "LINKS", {"fixture.so.1": "fixture.so"}):
            fetch_driver.verify(directory)
            (directory / "fixture.so").write_bytes(b"bad")
            with self.assertRaises(ValueError):
                fetch_driver.verify(directory)

    def test_manual_probe_rejects_unknown_sample(self):
        (self.root / "models/mixed.wav").write_bytes(b"unexpected")
        with self.assertRaises(npu.NpuUnavailable):
            _sample()

    def test_invalid_input_and_silence(self):
        for pcm in (b"", b"\x00", b"\x00\x00", b"\x00" * (npu.MAX_BYTES + 2)):
            with self.subTest(size=len(pcm)), self.assertRaises(npu.NpuUnavailable):
                self.session().transcribe(pcm)

    def test_timeout_kills_blocked_child_and_cancel_is_idempotent(self):
        (self.root / "openvino.py").write_text("import time\ntime.sleep(60)\n")
        with patch.object(npu, "FINAL_TIMEOUT", 0.1):
            session = self.session()
            process = session._worker
            with self.assertRaisesRegex(npu.NpuUnavailable, "超时"):
                session.transcribe(b"\x01\x00" * 480000)
            self.assert_reaped(process)
            self.assertEqual(self.events, ["started", "timeout"])
        session = self.session()
        process = session._worker
        session.close()
        session.close()
        self.assert_reaped(process)
        self.assertEqual(self.events[-2:], ["started", "cancelled"])

    def test_model_install_is_atomic_and_verified(self):
        self.assertTrue(set(npu.REQUIRED_FILES) <= fetch_model.FILES.keys())
        self.assertTrue(all(len(h) == 64 for _, h in fetch_model.FILES.values()))
        target = self.root / "new"
        data = b"known"
        fake = {"data.bin": (len(data), hashlib.sha256(data).hexdigest())}
        with patch.object(fetch_model, "FILES", fake), patch.object(fetch_model, "urlopen") as get:
            get.return_value = io.BytesIO(b"other")
            with self.assertRaises(ValueError):
                fetch_model.install(target)
            self.assertFalse(target.exists())
            get.return_value = io.BytesIO(data)
            fetch_model.install(target)
            fetch_model.install(target)
            self.assertEqual(get.call_count, 2)
            (target / "data.bin").write_bytes(b"other")
            with self.assertRaises(ValueError):
                fetch_model.install(target)
            self.assertEqual((target / "data.bin").read_bytes(), b"other")


if __name__ == "__main__":
    unittest.main()
