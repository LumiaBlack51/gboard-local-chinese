"""One manually stopped dictation per call. No microphone, model or ML imports at module import time."""
from array import array
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from queue import Full, Queue
import re
import select
import shutil
import subprocess
import threading
import wave

if __package__:
    from . import text_policy as policy
    from .levels import InputMeter
    from .acoustic import Acoustic
else:
    import text_policy as policy
    from levels import InputMeter
    from acoustic import Acoustic


RATE = 16_000
SEGMENT_SECONDS = 30  # Limit a decoder state / Whisper request, never the microphone.
END_SILENCE = 1.5
MAX_BYTES = RATE * 2 * SEGMENT_SECONDS
CHUNK = RATE // 10 * 2  # 100 ms of signed little-endian PCM16
RETRY_DELAYS = (.25, .6)
MODELS = Path(os.environ.get("GBOARD_VOICE_HOME") or "~/.local/share/gboard-local-voice").expanduser() / "models"


class VoiceError(Exception):
    """Short, localizable error message safe for the IME."""


class Cancelled(Exception):
    """Cancellation suppresses final output and learning."""


class Control:
    def __init__(self, meter=None):
        self.meter = meter or InputMeter()
        self.handsfree = threading.Event()
        self.long_form = False
        self.stopped = threading.Event()
        self.cancelled = threading.Event()

    def tap(self):
        # The decision arrives after key-up and can race model initialization.
        if not self.stopped.is_set():
            self.handsfree.set()
            self.meter.mode = 'tap'

    def stop(self):
        self.stopped.set()

    def cancel(self):
        self.cancelled.set()
        self.stop()

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()


def _wav(path):
    try:
        with wave.open(str(path), "rb") as file:
            if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
                raise VoiceError("测试音频须为 16 kHz 单声道 PCM16 WAV")
            left = file.getnframes()
            while left:
                need = min(left, CHUNK // 2)
                data = file.readframes(need)
                if len(data) != need * 2:
                    raise VoiceError("测试音频不完整")
                yield data
                left -= need
    except (wave.Error, EOFError, OSError) as exc:
        raise VoiceError("无法读取测试音频") from exc


def _mono(data):
    # A microphone array can have a silent channel or opposite polarities.
    # Keep a stable signal rather than letting the audio server cancel it out.
    stereo = array("h", data)
    left, right = stereo[::2], stereo[1::2]
    a = sum(x * x for x in left)
    b = sum(x * x for x in right)
    if a > 4 * b:
        return left.tobytes()
    if b > 4 * a:
        return right.tobytes()
    if sum(x * y for x, y in zip(left, right)) < 0:
        return left.tobytes()
    return array("h", ((x + y) // 2 for x, y in zip(left, right))).tobytes()


def _capture(process, control, done, queue):
    """Capture until a key or context change, with bounded buffering during model load."""
    carry = b""

    def enqueue(item):
        while not done.is_set():
            try:
                queue.put(item, timeout=.05)
                return
            except Full:
                if control.cancelled.is_set() and item is not None:
                    return

    def push(data):
        nonlocal carry
        data = carry + data
        end = len(data) & ~3
        if end:
            mono = _mono(data[:end])
            control.meter.feed(mono)
            enqueue(mono)
        carry = data[end:]

    try:
        while not done.is_set() and not control.stopped.is_set():
            if not select.select([process.stdout], [], [], 0.04)[0]:
                continue
            data = os.read(process.stdout.fileno(), CHUNK * 2)
            if not data:
                if not control.stopped.is_set() and not done.is_set():
                    enqueue(VoiceError("麦克风不可用，请检查音频输入"))
                break
            push(data)
    except (OSError, ValueError):
        enqueue(VoiceError("读取麦克风失败"))
    finally:
        try:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=0.4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            # Include the last complete frame even on immediate release.
            if control.stopped.is_set() and not control.cancelled.is_set() and not done.is_set():
                push(process.stdout.read())
        except (OSError, ValueError):
            enqueue(VoiceError("麦克风未正常关闭"))
        finally:
            process.stdout.close()
            enqueue(None)


@contextmanager
def _audio(wav, control):
    control.check()
    if wav is not None:
        yield _wav(wav)
        return
    if control.stopped.is_set():
        control.meter.result = "short"
        raise VoiceError("录音太短，按住快捷键说话，说完再松开")
    # The plugin may forcibly retire a stuck recognizer. Tie the recorder's
    # lifetime to the worker as well as closing it explicitly on normal exit.
    guard = ["setpriv", "--pdeathsig", "SIGKILL"] if shutil.which("setpriv") else []
    unbuffer = ["stdbuf", "-o0"] if shutil.which("stdbuf") else []
    try:
        process = subprocess.Popen(
            guard + unbuffer + ["pw-record", "--rate=16000", "--channels=2", "--format=s16", "--latency=50ms", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        )
    except OSError as exc:
        raise VoiceError("无法启动 PipeWire 录音") from exc
    queue = Queue(maxsize=512)
    done = threading.Event()
    reader = threading.Thread(target=_capture, args=(process, control, done, queue), name="voice-capture")
    reader.start()

    def chunks():
        while (item := queue.get()) is not None:
            if isinstance(item, VoiceError):
                raise item
            yield item

    try:
        yield chunks()
    finally:
        done.set()
        reader.join()


def _phrases(hotwords):
    if not hotwords:
        return None
    # This model ships no SentencePiece vocabulary. Use only complete in-vocabulary
    # Han terms for acoustic bias, leaving English and mixed terms to postprocessing.
    with (MODELS / "tokens.txt").open(encoding="utf-8") as tokens:
        known = {line.partition(" ")[0] for line in tokens}
    selected = {}
    for word in hotwords:
        if isinstance(word, str) and re.fullmatch(policy.HAN + "{2,12}", word) and set(word) <= known:
            selected[word] = None
            if len(selected) >= 64:
                break
    return "/".join(selected) or None


def _recognizer(sh, hotwords):
    phrases = _phrases(hotwords)
    recognizer = sh.OnlineRecognizer.from_transducer(
        tokens=str(MODELS / "tokens.txt"), encoder=str(MODELS / "encoder.int8.onnx"),
        decoder=str(MODELS / "decoder.onnx"), joiner=str(MODELS / "joiner.int8.onnx"),
        num_threads=1, provider="cpu", model_type="zipformer", sample_rate=RATE,
        decoding_method="modified_beam_search" if phrases else "greedy_search",
        max_active_paths=4, hotwords_score=1.5, enable_endpoint_detection=True,
        rule2_min_trailing_silence=END_SILENCE, rule3_min_utterance_length=SEGMENT_SECONDS,
    )
    return recognizer, recognizer.create_stream(hotwords=phrases)


def _punctuation(sh):
    path = MODELS / "model.int8.onnx"
    if not path.is_file():
        return None
    try:
        model = sh.OfflinePunctuationModelConfig(ct_transformer=str(path), num_threads=1)
        return sh.OfflinePunctuation(sh.OfflinePunctuationConfig(model=model)).add_punctuation
    except Exception:
        return None


def _decode(chunks, control, on_partial, hotwords, backup, drained=None, on_long=None, *, cpu_only=False):
    """An endpoint only rolls decoder state. No partial is committed to the application."""
    import sherpa_onnx as sh

    control.check()
    acoustic = Acoustic(MODELS, lambda words: _recognizer(sh, words), hotwords, control,
                        RATE, SEGMENT_SECONDS, END_SILENCE, cpu_only=cpu_only)
    predict = _punctuation(sh)
    segments = []
    recent = partial = ""
    segment_bytes = 0
    total = 0
    has_signal = False
    phrases = _phrases(acoustic.words)

    def finish_segment(*, stopping=False):
        nonlocal recent
        if not has_signal:
            return
        text = policy.normalize(acoustic.feed(final=True, retry_empty=stopping and not segments))
        if text:
            segments.append(text)
            recent = policy.normalize(recent + " " + text)[-160:]

    for chunk in chunks:
        control.check()
        total += len(chunk)
        if total > MAX_BYTES and not control.long_form:
            control.long_form = True
            if backup is not None:
                backup.clear()
            if on_long:
                on_long()
        if backup is not None and not control.long_form:
            backup.extend(chunk)

        # Keep a little leading padding, then skip digital silence only. This
        # does not use a fixed noise floor that could hide quiet speech.
        if not has_signal:
            has_signal = bool(chunk.strip(b"\x00"))
            if not has_signal and segment_bytes >= CHUNK * 3:
                continue

        segment_bytes += len(chunk)
        text = acoustic.feed(chunk)
        if text and text != partial and on_partial:
            on_partial(policy.sentence_case(policy.normalize(recent + " " + text))[-200:])
            partial = text

        # Flush a completed phrase or limit a very long continuous stream.
        # Discard only this segment's PCM, retaining the recognized words.
        if (text and acoustic.endpoint()) or segment_bytes >= MAX_BYTES:
            finish_segment()
            if recent and on_partial:
                on_partial(policy.sentence_case(recent))
            acoustic.reset(phrases)
            segment_bytes = 0
            has_signal = False
            partial = ""
    control.check()
    if drained is not None and not control.long_form and (segments or has_signal):
        drained()
    finish_segment(stopping=True)
    return policy.normalize(" ".join(segments)), predict


def _retry_quiet(pcm, control):
    # The ordinary decoder also sees personal hotwords. This one retry uses
    # greedy search without bias and a longer drain for quiet, clipped words.
    import numpy as np
    import sherpa_onnx as sh
    control.check()
    engine, stream = _recognizer(sh, ())
    a = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    a -= a.mean()
    gain = min(24.0, 12000 / max(1, float(np.max(np.abs(a)))))
    stream.accept_waveform(RATE, a * (gain / 32768.0))
    stream.accept_waveform(RATE, np.zeros(RATE, dtype=np.float32))
    stream.input_finished()
    while engine.is_ready(stream):
        control.check()
        engine.decode_stream(stream)
    return policy.normalize(engine.get_result(stream))


def _open_npu(meter):
    if os.environ.get("GBOARD_VOICE_BACKEND") != "npu":
        return None
    try:
        from npu import try_open
        return try_open(on_status=meter.npu_state)
    except Exception:
        meter.npu_state("failed")
        return None


_NUMBERS = re.compile(
    r"(?:[+−-]\s*)?(?:[A-Za-z_]*\d+[\dA-Za-z_]*(?:[.,:/-]\d+[\dA-Za-z_]*)*|"
    r"[负正]?[零〇一二两三四五六七八九十百千万亿]+)(?:[%％‰℃°])?|"
    r"(?i:(?<![a-z])(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|"
    r"sixty|seventy|eighty|ninety|hundred|thousand|million|billion|minus|plus)(?![a-z]))"
)


def _formatted(raw, predict):
    pieces = (policy.finish(policy.sentence_case(policy.punctuate(part, predict)))
              for part in policy.blocks(raw))
    return policy.normalize(" ".join(pieces))


def _alternative(npu, pcm, primary, predict, pending=None):
    """The optional model may suggest another reading, never replace the primary."""
    try:
        candidate = policy.normalize(pending.result() if pending else npu.transcribe(bytes(pcm)))
    except Exception:
        return None
    if not candidate or len(candidate) > 2048 or "\0" in candidate:
        return None
    candidate = _formatted(candidate, predict)
    if _NUMBERS.findall(primary) != _NUMBERS.findall(candidate):
        return None

    def content(text):
        return "".join(c for c in text.casefold() if c.isalnum())

    proposed = content(candidate)
    return candidate if proposed and proposed != content(primary) else None


def _qwen(chunks, control, partial, hotwords, lexicon, on_alternative):
    from . import qwen

    def load():
        from .qwen_npu import open_model
        return open_model(MODELS / 'qwen-w8', lexicon, control.check)

    words = None

    def fallback(pcm):
        nonlocal words
        if words is None:
            words = tuple(hotwords)
        raw, predict = _decode((pcm[i:i+CHUNK] for i in range(0, len(pcm), CHUNK)),
                               control, None, words, None)
        return _formatted(raw, predict)

    result = qwen.transcript(chunks, load, control, fallback, partial, lexicon=lexicon)
    meter = control.meter
    if not result.text or not any(c.isalnum() for c in result.text):
        meter.result, message = meter.failure()
        raise VoiceError(message)
    if result.confirm or (meter.frames and (meter.strongest < 40 or meter.duration_ms < 300)):
        meter.result = 'retry_confirm'
        meter.confirm = True
    elif result.alternative and on_alternative and len(result.alternative) <= 2048:
        on_alternative(result.alternative)
    control.check()
    return result.text


def _live(chunks, control, decode, on_retry):
    """Retry the decoder on the same input, never restart or re-meter capture."""
    source = iter(chunks)
    saved = []
    size = 0

    def replay():
        nonlocal size
        yield from saved
        for chunk in source:
            if size <= MAX_BYTES:
                size += len(chunk)
                if size <= MAX_BYTES:
                    saved.append(chunk)
                else:
                    # A suffix alone must never replace an entire dictation.
                    saved.clear()
            yield chunk

    meter = control.meter
    for attempt in range(len(RETRY_DELAYS) + 1):
        control.check()
        try:
            return decode(replay(), attempt)
        except (VoiceError, Cancelled, BrokenPipeError, ConnectionResetError):
            raise
        except Exception as exc:
            control.check()
            # Before capture starts the addon's startup timer owns recovery.
            meter.decoder_error = type(exc).__name__
            if (not size and not meter.frames) or size > MAX_BYTES or attempt == len(RETRY_DELAYS):
                meter.result = 'decoder_error'
                raise
        meter.decoder_retries = attempt + 1
        if on_retry:
            on_retry(attempt + 1)
        if control.cancelled.wait(RETRY_DELAYS[attempt]):
            raise Cancelled()


def run(wav=None, on_partial=None, control=None, hotwords=(), on_alternative=None, lexicon=lambda: None,
        on_retry=None):
    """Return one transcript. WAV mode never launches a recorder.

    on_alternative(str) receives at most one formatted, distinct NPU transcript
    for explicit selection. The callback runs on the calling thread before return.
    """
    control = control or Control()

    def decode(chunks, attempt):
        # A hotword generator may already be consumed. The last attempt
        # bypasses both accelerators and all optional vocabulary.
        cpu_only = attempt == len(RETRY_DELAYS)
        result = _recognize(chunks, wav, on_partial, control, hotwords if not attempt else (),
                            on_alternative, lexicon, cpu_only=cpu_only)
        meter = control.meter
        if cpu_only and meter.frames and (meter.strongest < 40 or meter.duration_ms < 300):
            meter.result = 'retry_confirm'
            meter.confirm = True
        return result

    try:
        with _audio(wav, control) as chunks:
            if wav is not None:
                return decode(chunks, 0)
            return _live(chunks, control, decode, on_retry)
    except Cancelled:
        raise
    except VoiceError:
        control.check()
        raise
    except Exception as exc:
        control.check()
        if control.meter.decoder_retries:
            raise VoiceError("自动重试后仍无法识别，请检查语音模型和运行环境") from exc
        raise VoiceError("离线识别失败，请检查语音模型和运行环境") from exc


def _recognize(chunks, wav, on_partial, control, hotwords, on_alternative, lexicon, *, cpu_only):
    if cpu_only:
        control.meter.encoder = 'fallback'
        control.meter.npu_state('off')
    elif os.environ.get('GBOARD_VOICE_BACKEND') == 'qwen':
        return _qwen(chunks, control, on_partial, hotwords, lexicon, on_alternative)
    npu = pool = pending = None

    def release_second_pass():
        nonlocal npu
        # A single Whisper request cannot cover a long dictation. In
        # particular, never offer just its last 30 seconds as a replacement.
        if npu is not None:
            npu.close()
            npu = None
            control.meter.npu_state("long_audio")

    def launch_second_pass():
        nonlocal pool, pending
        # Once recording is complete, overlap Whisper with the CPU tail and punctuation.
        if npu is not None and len(pcm) >= 9600:
            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice-final")
            pending = pool.submit(npu.transcribe, bytes(pcm))

    try:
        if not cpu_only and on_alternative is not None:
            npu = _open_npu(control.meter)
        pcm = bytearray() if npu is not None or wav is None else None
        raw, predict = _decode(chunks, control, on_partial, hotwords, pcm,
                               drained=launch_second_pass if npu is not None else None,
                               on_long=release_second_pass, cpu_only=cpu_only)
        control.check()
        if not raw and wav is None:
            meter = control.meter
            state, message = meter.failure()
            if state not in ("short", "silent") and pcm:
                # Try the neural alternative only for a non-trivial signal. A
                # secondary-only transcript always requires explicit confirmation.
                if npu is not None and meter.strongest >= 45:
                    try:
                        other = policy.normalize(pending.result() if pending else npu.transcribe(bytes(pcm)))
                    except Exception:
                        other = ""
                    control.check()
                    if 0 < len(other) <= 2048 and any(c.isalnum() for c in other):
                        meter.confirm = True
                        meter.result = "npu_confirm"
                        return _formatted(other, predict)
                if meter.duration_ms <= 8000 and meter.peak >= 8:
                    raw = _retry_quiet(pcm, control)
                    control.check()
                    if raw:
                        meter.confirm = True
                        meter.result = "retry_confirm"
                        return _formatted(raw, predict)
            meter.result = state
            raise VoiceError(message)
        if not raw:
            raise VoiceError("没有识别到语音，请重试")
        result = _formatted(raw, predict)
        control.check()
        if npu is not None:
            alternative = _alternative(npu, pcm, result, predict, pending)
            control.check()
            if alternative:
                on_alternative(alternative)
        control.check()
        return result
    finally:
        if npu is not None:
            npu.close()
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
