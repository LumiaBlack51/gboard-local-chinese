"""Microphone failure handling, synthetic inputs only."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from worker import recognize
from worker.levels import InputMeter


class TestMeter(unittest.TestCase):
    def test_meter_and_classification(self):
        received = []
        meter = InputMeter(received.append)
        self.assertEqual(meter.failure()[0], 'short')
        meter.feed(bytes(32000))
        self.assertEqual(received, [0])
        self.assertEqual(meter.failure()[0], 'silent')
        meter.feed(b'\x10\x00' * 3200)
        self.assertEqual(meter.failure()[0], 'quiet')
        meter.feed(b'\xff\x7f' * 3200)
        self.assertEqual(meter.failure()[0], 'unclear')
        self.assertEqual(meter.report()['audio_ms'], 1400)
        self.assertEqual(meter.report()['peak'], 32767)

    def test_session_metadata_only(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'XDG_RUNTIME_DIR': temp}):
            m = InputMeter()
            m.feed(b'\0\0'*16000)
            m.npu_state('timeout')
            m.publish()
            path = Path(temp)/'gboard-local-voice/last.json'
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(set(json.loads(path.read_text())), {'result', 'mode', 'audio_ms', 'first_audio_ms', 'peak', 'max_rms', 'rms', 'npu', 'encoder'})
            m.npu_state('ok')
            m.publish()
            self.assertEqual(json.loads(path.read_text())['npu'], 'ok')
            self.assertEqual(len(list(path.parent.iterdir())), 1)

    def test_retry_is_never_automatic(self):
        for rms in (0, 18, 235):
            ctrl = recognize.Control()
            pcm = bytes((rms,0))*16000
            ctrl.meter.feed(pcm)
            npu = MagicMock()
            npu.transcribe.return_value = '备选内容'
            def empty(*args, **kwargs):
                args[-1].extend(pcm)
                return '', None
            with patch.object(recognize, '_audio', return_value=nullcontext(iter(()))), \
                 patch.object(recognize, '_decode', side_effect=empty), \
                 patch.object(recognize, '_open_npu', return_value=npu), \
                 patch.object(recognize, '_retry_quiet', return_value='再次识别'):
                if rms == 0:
                    with self.assertRaisesRegex(recognize.VoiceError,'静音'):
                        recognize.run(control=ctrl,on_alternative=self.fail)
                    npu.transcribe.assert_not_called()
                else:
                    value = recognize.run(control=ctrl,on_alternative=self.fail)
                    self.assertTrue(ctrl.meter.confirm)
                    self.assertEqual(value, '备选内容。' if rms > 45 else '再次识别。')
