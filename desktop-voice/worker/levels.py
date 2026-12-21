"""Transient statistics only. Never write PCM, recognized text or device names."""
from array import array
from bisect import bisect_right
import json
import math
import os
from pathlib import Path
import tempfile
import time


class InputMeter:
    def __init__(self, notify=None):
        self.notify = notify
        self.started = time.monotonic()
        self.first = None
        self.sent = 0
        self.frames = self.peak = self.strongest = 0
        self.energy = 0
        self.npu = 'off'
        self.encoder = 'cpu'
        self.mode = 'hold'
        self.confirm = False
        self.result = 'cancelled'
        self.decoder_retries = 0
        self.decoder_error = None

    def npu_state(self, status):
        self.npu = status

    def feed(self, pcm):
        samples = array('h', pcm)
        if not samples:
            return
        now = time.monotonic()
        if self.first is None:
            self.first = round((now - self.started) * 1000)
        energy = sum(x * x for x in samples)
        peak = max(abs(max(samples)), abs(min(samples)))
        self.frames += len(samples)
        self.energy += energy
        self.peak = max(self.peak, peak)
        rms = math.sqrt(energy / len(samples))
        self.strongest = max(self.strongest, round(rms))
        if self.notify and now - self.sent >= .09:
            self.sent = now
            try:
                self.notify(bisect_right((24, 90, 240, 620, 1700), rms))
            except OSError:
                self.notify = None

    @property
    def duration_ms(self):
        return round(self.frames / 16)

    def failure(self):
        if self.duration_ms < 300:
            return 'short', '录音太短，按住快捷键说话，说完再松开'
        if self.peak < 4:
            return 'silent', '麦克风只有静音，请检查静音键和输入设备'
        if self.strongest < 40:
            return 'quiet', '麦克风声音很小，请靠近一些再试'
        return 'unclear', f'已录 {self.duration_ms / 1000:.1f} 秒，未听清，请重试'

    def report(self):
        data = dict(result=self.result, mode=self.mode, audio_ms=self.duration_ms, first_audio_ms=self.first,
                    peak=self.peak, max_rms=self.strongest,
                    rms=round(math.sqrt(self.energy / max(1, self.frames))), npu=self.npu, encoder=self.encoder)
        if self.decoder_error:
            data.update(decoder_error=self.decoder_error, decoder_retries=self.decoder_retries)
        return data

    def publish(self):
        # Single most recent operation in the session's private runtime directory.
        runtime = os.environ.get('XDG_RUNTIME_DIR')
        if not runtime or not os.path.isabs(runtime):
            return
        try:
            path = Path(runtime) / 'gboard-local-voice'
            path.mkdir(mode=0o700, exist_ok=True)
            if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
                return
            with tempfile.NamedTemporaryFile(dir=path, mode='w', delete=False) as f:
                json.dump(self.report(), f)
            os.replace(f.name, path / 'last.json')
        except OSError:
            pass
