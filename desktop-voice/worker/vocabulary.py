"""Personal terms, keyboard snapshots and read-only Rime character pronunciations."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import tempfile
import time

HAN = r'[\u3400-\u9fff]'
TERM = re.compile(r'[A-Za-z\u3400-\u9fff][A-Za-z\u3400-\u9fff0-9+#._ -]{0,31}')
CODE = re.compile('[a-z]{2,96}')
FILE = 'voice-terms.tsv'
MAX_ENTRIES = 4096


def rime_dir():
    data = Path(os.getenv('XDG_DATA_HOME') or Path.home() / '.local/share')
    return Path(os.getenv('GBOARD_VOICE_RIME') or data / 'fcitx5/rime')


def key(text):
    return ''.join(text.split()).lower()


def rows(path, limit=16 << 20):
    try:
        if not path.is_file() or path.stat().st_size > limit:
            return
        with path.open(encoding='utf-8-sig') as stream:
            for line in stream:
                if not line.startswith('#') and len(line) <= 512:
                    yield line.rstrip('\r\n').split('\t')
    except (OSError, UnicodeError):
        return


def readings(root):
    table = {}
    for fields in rows(root / 'cn_dicts/8105.dict.yaml'):
        if len(fields) >= 3 and len(fields[0]) == 1 and fields[2].isdigit():
            ch, py, wt = fields[:3]
            if re.fullmatch('[a-z]{1,6}', py):
                table.setdefault(ch, []).append((int(wt), py))
    return {ch: tuple(dict.fromkeys(py for _, py in sorted(values, reverse=True)))
            for ch, values in table.items()}


def spelling(word, chars):
    # Keep keyboard codes distinct from acoustic aliases. Let the user override polyphony.
    code = ''.join(chars.get(c, (c,))[0] for c in word)
    return re.sub('[^a-z]', '', code.lower())


def valid(text):
    return (text == text.strip() and TERM.fullmatch(text) is not None and
            len(key(text)) >= 2 and '..' not in text and not text.endswith('.'))


def personal(root, *, include_disabled=False):
    path = root / FILE
    if not path.exists():
        return {}
    if path.stat().st_size > 2 << 20:
        raise ValueError('本地语音词表过大')
    header, sep, body = path.read_bytes().partition(b'\n')
    if not sep or header != b'# snapshot ' + hashlib.sha256(body).hexdigest().encode():
        raise ValueError('本地语音词表校验失败，已停止写入')
    result = {}
    for line in body.decode().splitlines():
        word, code, score, stamp, alias = line.split('\t')
        if not (valid(word) and CODE.fullmatch(code) and valid(alias)
                and -5 <= int(score) <= 100 and stamp.isdigit()):
            raise ValueError('本地语音词条格式无效')
        # Zero is a built-in opt-out. It contains no personal aliases and is
        # never offered as a learned term by the editor or the Lua translator.
        if include_disabled or int(score) != 0:
            result[(word, code, alias)] = (int(score), int(stamp))
    return result


def update(root, changes=(), forget=None):
    """Merge under lock, then atomically replace one Lua-readable snapshot.

    Changes are (word, keyboard code, acoustic alias, score delta). No recognized
    sentence, microphone data, or automatic acceptance is an input to this API.
    """
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / '.voice-terms.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        items = personal(root, include_disabled=True)
        if forget is not None:
            items = {k: v for k, v in items.items() if k[0] != forget}
        for word, code, heard, delta in changes:
            alias = ' '.join((heard or word).split())
            if not valid(word) or not valid(alias) or not CODE.fullmatch(code):
                raise ValueError('请检查词语和读音，编码需为 2 至 96 个小写字母')
            k = word, code, alias.lower()
            # Different spacing/case for one spoken form maps to the same key.
            # A later explicit correction supersedes a previous rejection.
            stamp = time.time_ns() // 1_000_000
            for other in list(items):
                if key(other[2]) != key(alias):
                    continue
                stamp = max(stamp, items[other][1] + 1)
                if other != k and other[0] == word:
                    del items[other]
            old = items.get(k, (0, 0))[0]
            # A rejection immediately disables a previous automatic substitution.
            score = min(100, max(0, old) + delta) if delta > 0 else max(-5, min(0, old) + delta)
            items[k] = score, stamp
        if len(items) > MAX_ENTRIES:
            raise ValueError('语音词库已满，请先移除部分别名')
        body = ''.join(f'{w}\t{c}\t{n}\t{t}\t{a}\n' for (w, c, a), (n, t) in sorted(
            items.items(), key=lambda pair: pair[1], reverse=True)).encode()
        fd, temp = tempfile.mkstemp(dir=root, prefix='.voice-terms-')
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(b'# snapshot ' + hashlib.sha256(body).hexdigest().encode() + b'\n' + body)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, root / FILE)
        finally:
            Path(temp).unlink(missing_ok=True)


def keyboard_rows(root):
    # Only exported aggregate records. Never open LevelDB and never import sentences.
    for name in ('cloud-phrases.tsv', 'custom_phrase.txt', 'en_dicts/cn_en.txt',
                 'local-native-learning.tsv', 'cloud-learning.tsv', 'voice-local/keyboard.tsv'):
        for fields in rows(root / name):
            if len(fields) < 2:
                continue
            w, c = fields[:2]
            if len(fields) == 4 and fields[2].isdigit() and fields[3].isdigit():
                yield w, c, min(1000000, int(fields[2])), int(fields[3])
            else:
                yield w, c, 0, 0
    # Read most recent local choices too, even between scheduled syncs.
    files = (root / 'selection-learning').glob('*.tsv')
    for path in files:
        for fields in rows(path, limit=1 << 20):
            if len(fields) == 4 and fields[2].isdigit() and fields[3].isdigit():
                yield fields[0], fields[1], min(int(fields[2]), 1000000), int(fields[3])
