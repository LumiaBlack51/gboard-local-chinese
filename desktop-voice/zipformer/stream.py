"""Streaming transducer for the bilingual 2023-02-20 mobile Zipformer.

The encoder has a pluggable device. Feature extraction, decoder context,
token indices, frame cadence and Han hotword scoring match Sherpa-ONNX 1.13.8.
English and mixed phrases can additionally bias the bilingual BPE paths.
Only one utterance is kept. No model is loaded until create() is called.
"""
from dataclasses import dataclass
from pathlib import Path
import re

import numpy as np

from .bpe_bias import BpeBias


# Fixed by the installed model's ONNX metadata (T, decode_chunk_len).
_WINDOW, _SHIFT = 39, 32
_BLANK, _UNK = 0, 2
_CJK_GAP = re.compile(r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])")


def _cpu_session(path, threads=1):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])


class ReferenceEncoder:
    """CPU baseline for testing the exact same feature and decoding paths."""

    def __init__(self, path):
        # Match the worker's one-thread reference. Quantized reductions can
        # otherwise move borderline token decisions between adjacent chunks.
        self.session = _cpu_session(path)
        self.outputs = [x.name for x in self.session.get_outputs()]

    def initial_state(self):
        return {i.name: np.zeros(i.shape, dtype=np.int64 if i.type == "tensor(int64)" else np.float32)
                for i in self.session.get_inputs() if i.name != "x"}

    def __call__(self, inputs):
        return dict(zip(self.outputs, self.session.run(None, inputs)))


@dataclass
class _Path:
    # The two initial decoder values are masked context and blank, not text.
    ids: tuple = (-1, _BLANK)
    score: float = 0.0
    trailing: int = 0
    prefix: tuple = ()
    bpe: str = ''


class _Bias:
    """Keep one pending prefix per path. Revoke incomplete matches on divergence."""

    def __init__(self, hotwords, symbols):
        token_id = {s: i for i, s in symbols.items()}
        self.words = set()
        if isinstance(hotwords, str):
            hotwords = hotwords.split("/")
        hotwords = tuple(hotwords or ())
        self.bpe = None
        if any(isinstance(w, str) and re.search('[a-zA-Z]', w) for w in hotwords):
            self.bpe = BpeBias(hotwords, symbols)
        if self.bpe and not self.bpe.terms:
            self.bpe = None
        for word in hotwords:
            if (isinstance(word, str) and re.fullmatch(r"[\u3400-\u9fff]{2,12}", word)
                    and all(c in token_id for c in word)):
                self.words.add(tuple(token_id[c] for c in word))
                if len(self.words) >= 64:
                    break
        self.prefixes = {w[:n] for w in self.words for n in range(1, len(w) + 1)}

    def advance(self, prefix, token):
        pending = prefix + (token,)
        while pending and pending not in self.prefixes:
            pending = pending[1:]
        for i in range(len(pending)):
            if pending[i:] in self.words:
                return (), 1.5 * (len(pending) - i - len(prefix))
        return pending, 1.5 * (len(pending) - len(prefix))


class _Stream:
    def __init__(self, state):
        import kaldi_native_fbank as knf
        opts = knf.FbankOptions()
        opts.frame_opts.samp_freq = 16000
        opts.frame_opts.dither = 0
        opts.frame_opts.snip_edges = False
        opts.mel_opts.num_bins = 80
        opts.mel_opts.low_freq = 20
        opts.mel_opts.high_freq = -400
        self.bank = knf.OnlineFbank(opts)
        self.offset = 0
        self.state = state
        self.paths = [_Path()]
        self.contexts = self.decoder_out = None
        self.text = ""
        self.trailing = 0
        self.beam = False

    def accept_waveform(self, sample_rate, samples):
        if sample_rate != 16000:
            raise ValueError("Zipformer expects 16 kHz mono audio")
        self.bank.accept_waveform(sample_rate, samples)

    def input_finished(self):
        self.bank.input_finished()


class _Recognizer:
    def __init__(self, root, encoder, hotwords, silence, max_seconds):
        self.encoder = encoder
        self.silence = silence
        self.max_seconds = max_seconds
        self.decoder = _cpu_session(root / "decoder.onnx")
        self.joiner = _cpu_session(root / "joiner.int8.onnx")
        self.symbols = {}
        for line in (root / "tokens.txt").read_text(encoding="utf-8").splitlines():
            piece, index = line.rsplit(maxsplit=1)
            self.symbols[int(index)] = piece.replace("▁", " ")
        self.bias = _Bias(hotwords, self.symbols)
        if self.bias.bpe:
            self.starts = np.asarray(self.bias.bpe.starts, dtype=np.intp)

    def create_stream(self):
        return _Stream(self.encoder.initial_state())

    @staticmethod
    def is_ready(stream):
        return stream.bank.num_frames_ready > stream.offset + _WINDOW

    @staticmethod
    def get_result(stream):
        return stream.text

    def is_endpoint(self, stream):
        silence = min(2.4, self.silence) if stream.text else 2.4
        return stream.trailing * .04 >= silence or stream.offset >= 100 * self.max_seconds

    def _step(self, stream, frame):
        contexts = [path.ids[-2:] for path in stream.paths]
        if stream.contexts != contexts:
            stream.decoder_out, = self.decoder.run(None, {"y": np.asarray(contexts, dtype=np.int64)})
            stream.contexts = contexts
        acoustic = frame[None, :] if len(contexts) == 1 else np.repeat(frame[None, :], len(contexts), axis=0)
        logits, = self.joiner.run(None, {"decoder_out": stream.decoder_out, "encoder_out": acoustic})
        if self.bias.words or stream.beam:
            stream.paths = self._beam(stream.paths, logits)
            return
        top = stream.paths[0]
        token = int(logits.argmax())
        # With no Han words, keep the original greedy decoder until a Latin
        # start lies within two log units of the best acoustic symbol.
        if (self.bias.bpe and self.starts.size and
                logits[0, self.starts].max() >= logits[0, token] - 2.):
            stream.beam = True
            stream.paths = self._beam(stream.paths, logits)
        elif token in (_BLANK, _UNK):
            top.trailing += 1
        else:
            if self.bias.bpe:
                top.bpe, delta = self.bias.bpe.advance(top.bpe, token, top.ids[-1])
                top.score += delta
            top.ids += (token,)
            top.trailing = 0

    def _beam(self, paths, logits):
        # Modified beam search emits at most one symbol per 40 ms frame.
        # Han scoring remains after pruning, exactly as on the CPU reference.
        logits -= logits.max(axis=1, keepdims=True)
        logits -= np.log(np.exp(logits).sum(axis=1, keepdims=True))
        logits += np.asarray([p.score for p in paths], dtype=np.float32)[:, None]
        flat = logits.ravel()
        bpe = self.bias.bpe
        next_prefix = {}
        if bpe:
            # Inspect only the closest acoustic alternatives. Never inject
            # dictionary tokens or expand the four-path decoder state.
            size = min(12, flat.size)
            shortlist = np.argpartition(flat, -size)[-size:]
            for index in shortlist:
                row, token = divmod(int(index), logits.shape[1])
                prev = paths[row]
                if token not in (_BLANK, _UNK):
                    next_prefix[index], delta = bpe.advance(prev.bpe, token, prev.ids[-1])
                    flat[index] += delta
            winners = shortlist[np.argsort(flat[shortlist])[::-1][:4]]
        else:
            top = np.argpartition(flat, -4)[-4:]
            winners = top[np.argsort(flat[top])[::-1]]
        merged = {}
        for index in winners:
            row, token = divmod(int(index), logits.shape[1])
            prev = paths[row]
            score = float(flat[index])
            if token in (_BLANK, _UNK):
                path = _Path(prev.ids, score, prev.trailing + 1, prev.prefix, prev.bpe)
            else:
                prefix, bonus = self.bias.advance(prev.prefix, token)
                path = _Path(prev.ids + (token,), score + bonus, 0, prefix, next_prefix.get(index, ''))
            if path.ids in merged:
                old = merged[path.ids]
                old.score = float(np.logaddexp(old.score, path.score))
            else:
                merged[path.ids] = path
        return list(merged.values())

    def decode_stream(self, stream):
        if not self.is_ready(stream):
            raise ValueError("Not enough feature frames")
        features = np.stack([stream.bank.get_frame(stream.offset + i) for i in range(_WINDOW)])
        result = self.encoder({"x": features[None, :, :], **stream.state})
        encoded = result["encoder_out"]
        if encoded.shape != (1, 8, 512) or not np.isfinite(encoded).all():
            raise ValueError("Invalid Zipformer encoder output")
        stream.state = {name: result["new_" + name] for name in stream.state}
        stream.offset += _SHIFT
        stream.bank.pop(_SHIFT)
        for frame in encoded[0]:
            self._step(stream, frame)
        def rank(path):
            pending = self.bias.bpe.unearned(path.bpe) if self.bias.bpe else 0.
            return (path.score - pending) / len(path.ids)

        best = max(stream.paths, key=rank)
        stream.trailing = best.trailing
        text = "".join(self.symbols[token] for token in best.ids[2:])
        stream.text = _CJK_GAP.sub("", text.strip())


def create(model_dir, encoder, hotwords=(), *, endpoint_silence=1.5, max_seconds=30):
    """Return a recognizer and stream compatible with worker.recognize._decode.

    The caller owns the encoder, which provides initial_state() and accepts the
    original ONNX input mapping. Pass None for the CPU reference implementation.
    """
    root = Path(model_dir)
    if encoder is None:
        encoder = ReferenceEncoder(root / "encoder.int8.onnx")
    engine = _Recognizer(root, encoder, hotwords, endpoint_silence, max_seconds)
    return engine, engine.create_stream()
