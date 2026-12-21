"""One edit batch on a private socket. No recorder, model, clipboard or logs."""
import sys

from .adaptive import learn
from .vocabulary import rime_dir


def main():
    frame = sys.stdin.buffer.readline(32771)
    if not frame.endswith(b'\n') or frame.count(b'\t') != 1:
        return 1
    try:
        before, after = frame[:-1].decode('utf-8').split('\t')
        learn(rime_dir(), before, after)
    except (ValueError, OSError):
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
