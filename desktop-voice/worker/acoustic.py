"""A single-utterance Zipformer with bounded replay on accelerator failure."""
import os


def requested():
    return os.getenv('GBOARD_VOICE_ENCODER') == 'npu'


def open_encoder(models):
    from zipformer.encoder import load_prepared
    return load_prepared(models.parent / 'cache/zipformer')


class Acoustic:
    def __init__(self, models, cpu_factory, hotwords, control, rate, duration, silence, *, cpu_only=False):
        self.npu = False
        self.control = control
        self.rate = rate
        self.cpu_factory = cpu_factory
        self.audio = bytearray()
        encoder = None
        if not cpu_only and requested():
            try:
                encoder = open_encoder(models)
            except Exception:
                control.meter.encoder = 'fallback'
        self.words = tuple(hotwords or ())
        if encoder is not None:
            try:
                from zipformer.stream import create
                self.engine, self.stream = create(models, encoder, self.words,
                                                 endpoint_silence=silence, max_seconds=duration)
                self.npu = True
                return
            except Exception:
                control.meter.encoder = 'fallback'
        self.engine, self.stream = self.cpu_factory(self.words)

    def _run(self, data, final):
        import numpy as np
        engine, stream = self.engine, self.stream
        if data:
            samples = np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768
            stream.accept_waveform(self.rate, samples)
        if final:
            stream.accept_waveform(self.rate, np.zeros(self.rate // 2, dtype=np.float32))
            stream.input_finished()
        while engine.is_ready(stream):
            self.control.check()
            engine.decode_stream(stream)
            if self.npu:
                self.control.meter.encoder = 'npu'
        return engine.get_result(stream)

    def _replay(self, final):
        self.control.check()
        self.npu = False
        self.control.meter.encoder = 'fallback'
        self.engine, self.stream = self.cpu_factory(self.words)
        text = self._run(self.audio, final)
        self.audio = None
        return text

    def feed(self, data=b'', *, final=False, retry_empty=True):
        if not self.npu:
            return self._run(data, final)
        self.audio.extend(data)
        try:
            text = self._run(data, final)
        except Exception:
            # Discard the partial NPU state; replay the same samples exactly once.
            return self._replay(final)
        # Strongest is a session-wide reading. An empty stretch of room noise
        # after speech is normal, and must not demote later phrases to the CPU.
        if final and retry_empty and not text.strip() and self.control.meter.strongest >= 40:
            return self._replay(True)
        return text

    def reset(self, phrases):
        """Reuse loaded weights and discard only completed decoder state."""
        self.audio = bytearray() if self.npu else None
        if self.npu:
            try:
                self.stream = self.engine.create_stream()
                return
            except Exception:
                self.control.check()
                self.control.meter.encoder = 'fallback'
                self.npu = False
                self.engine, self.stream = self.cpu_factory(self.words)
                return
        self.stream = self.engine.create_stream(hotwords=phrases)

    def endpoint(self):
        return self.engine.is_endpoint(self.stream)
