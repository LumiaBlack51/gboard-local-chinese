"""One Fcitx utterance. Traffic flows on a private socketpair, never via clipboard."""
import os
from queue import Queue
import re
import sys
from threading import Thread

from .correct import Review
from .review import review_text
from .lex_cache import prepare
from .vocabulary import rime_dir


def transmit(*fields):
    frame = '\t'.join(re.sub(r'[\x00-\x1f\x7f]', ' ', f) for f in fields) + '\n'
    sys.stdout.buffer.write(frame.encode())
    sys.stdout.buffer.flush()


def listen(control, decisions):
    # os.read avoids holding a buffered Python stream lock during interpreter exit.
    try:
        buf = b''
        while len(buf) < 128:
            chunk = os.read(0, 128)
            if not chunk:
                break
            buf += chunk
            while b'\n' in buf:
                command, buf = buf.split(b'\n', 1)
                if command == b'tap':
                    control.tap()
                elif command == b'stop':
                    control.stop()
                elif re.fullmatch(rb'(accept\t[0-5]|learn\t[1-5]|original)', command):
                    decisions.put(command.decode('ascii'))
                    return
                else:
                    control.cancel()
                    decisions.put('cancel')
                    return
    except OSError:
        pass
    control.cancel()
    decisions.put('cancel')


def present(review, root, decisions):
    for word, _ in review.terms:
        transmit('term', word)
    transmit('final', review.raw, review.default, *(v for v, _ in review.alternatives))
    command = decisions.get()
    try:
        review.feedback(root, command)
    except (OSError, ValueError):
        print('本地语音词库未写入，请检查词库文件及权限。', file=sys.stderr)


def run(wav=None):
    from . import recognize
    panel_v2 = os.environ.get('GBOARD_VOICE_LEVELS') == '1'
    meter = recognize.InputMeter((lambda level: transmit('level', str(level))) if panel_v2 else None)
    control = recognize.Control(meter)
    decisions = Queue()
    Thread(target=listen, args=(control, decisions), daemon=True).start()
    root = rime_dir()
    lex = []
    alternatives = []

    def load_lexicon():
        try:
            from .technical import open_index
            prepare(root, lex.append, technical=open_index())
        except (ValueError, OSError):
            pass

    def words():
        preparation.join(.025)
        if lex:
            yield from lex[-1].hotwords()

    def partial(text):
        if not control.cancelled.is_set() and text:
            transmit('partial', text)

    def retry(attempt):
        alternatives.clear()
        if os.environ.get('GBOARD_VOICE_RETRY') == '1' and not control.cancelled.is_set():
            transmit('retry', f'{attempt}/{len(recognize.RETRY_DELAYS)}')

    preparation = Thread(target=load_lexicon, daemon=True)
    preparation.start()
    try:
        text = recognize.run(wav=wav, on_partial=partial, on_retry=retry, control=control, hotwords=words(),
                             on_alternative=alternatives.append, lexicon=lambda: lex[-1] if lex else None)
        if control.cancelled.is_set():
            return
        backend = 'ok' if meter.encoder == 'npu' else meter.npu
        if panel_v2 and backend in ('ok', 'timeout', 'unavailable', 'failed'):
            transmit('backend', backend)
        if meter.confirm:
            if panel_v2:
                transmit('confirm', text)
                decisions.get()
            else:
                transmit('error', '未听清，请按住快捷键重试')
            return
        if not text.strip():
            transmit('error', '没有听清，请重试')
            return
        preparation.join(.05)
        if lex:
            review = review_text(lex[-1], text)
        else:
            review = Review(text, text, [], [], [])
        if not control.cancelled.is_set():
            if alternatives:
                review.add_alternative(alternatives[0])
            meter.result = "recognized"
            present(review, root, decisions)
    except recognize.Cancelled:
        return
    except recognize.VoiceError as error:
        if meter.result == 'cancelled':
            meter.result = 'audio_error'
        transmit('error', str(error))
    except (BrokenPipeError, ConnectionResetError):
        control.cancel()
    except Exception:
        meter.result = 'error'
        transmit('error', '本地语音暂不可用，请检查模型和音频设备')
    finally:
        if wav is None and panel_v2:
            meter.publish()


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--wav', type=Path, help='从本地文件输入，禁用麦克风')
    run(p.parse_args().wav)
