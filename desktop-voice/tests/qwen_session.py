"""Offline PCM session for testing pause handling. No microphone or timer."""
from array import array
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from worker.qwen import possible_echo as detect_echo

RATE = 16000
FRAME = 2 * RATE // 50  # 20 ms, mono PCM16
GAP = 50  # one full second
GUARD = 10  # keep 200 ms next to the speech on both sides


def silent(frame):
    # Use the meter's digital-silence floor. A weak syllable or a short
    # transient is enough to keep the frame. Never use a speech RMS cutoff.
    samples = array('h', frame)
    return min(samples) > -4 and max(samples) < 4


def frames(chunks):
    tail = b''
    for chunk in chunks:
        data = tail + chunk
        end = len(data) // FRAME * FRAME
        for i in range(0, end, FRAME):
            yield data[i:i + FRAME]
        tail = data[end:]
    if len(tail) % 2:
        raise ValueError('Incomplete PCM sample')
    if tail:
        yield tail


def split_pauses(chunks, seconds=6):
    """Bound memory during pauses. Only end-of-input ends the session.

    A long pause separates utterances. Flush once, then wait for more PCM
    without decoding a series of empty windows. Preserve short gaps verbatim.
    """
    if seconds < 2:
        raise ValueError('Window must be at least two seconds')
    limit = seconds * RATE * 2
    pending = bytearray()
    quiet = bytearray()
    paused = False

    def flush():
        pcm = bytes(pending)
        pending.clear()
        return pcm.ljust(FRAME, b'\0')

    for frame in frames(chunks):
        if silent(frame):
            quiet.extend(frame)
            if len(quiet) >= GAP * FRAME:
                paused = True
                if pending:
                    pending.extend(quiet[:min(GUARD * FRAME, limit - len(pending))])
                    yield flush()
            if paused:
                del quiet[:-GUARD * FRAME]
            continue
        paused = False
        if len(pending) + len(quiet) + len(frame) > limit:
            # Prefer the pause over a mid-word cut. Never discard an active frame.
            room = limit - len(pending)
            pending.extend(quiet[:room])
            del quiet[:room]
            yield flush()
        pending.extend(quiet)
        quiet.clear()
        pending.extend(frame)
    if pending:
        pending.extend(quiet[:limit - len(pending)])
        yield flush()


def windows(chunks, seconds=6):
    """Yield fixed PCM windows without moving boundaries across a pause."""
    if seconds <= 0:
        raise ValueError('Window length must be positive')
    pending = bytearray()
    size = seconds * RATE * 2
    for data in chunks:
        view = memoryview(data)
        while view:
            piece = view[:size - len(pending)]
            pending.extend(piece)
            view = view[len(piece):]
            if len(pending) == size:
                yield bytes(pending)
                pending.clear()
    if len(pending) % 2:
        raise ValueError('Incomplete PCM sample')
    if pending:
        yield bytes(pending)


def transcribe(chunks, factory, seconds=6, check=lambda: None, *, splitter=windows):
    """Create one decoder on first speech, release it on return or exception."""
    run = None
    result = []

    def checked():
        for chunk in chunks:
            check()
            yield chunk

    for pcm in splitter(checked(), seconds):
        if not pcm or silent(pcm):
            continue
        pcm = pcm.ljust(FRAME, b'\0')
        check()
        if run is None:
            run = factory()
        check()
        text, _ = run(pcm)
        check()
        result.append(text)
    check()
    return result


def possible_echo(text, hints):
    """Flag contiguous prompt copying. A match never authorizes deletion."""
    return detect_echo(text, hints.split(','))
