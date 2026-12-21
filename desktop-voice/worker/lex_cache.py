"""One private, disposable index of the existing keyboard dictionaries per login."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .correct import Lexicon
from .vocabulary import FILE

# Rime emits its per-code .tsv files by atomic rename. That also changes the
# directory's timestamp, avoiding ~11k open()/read() pairs on every dictation.
INPUTS = ('cloud-phrases.tsv', 'custom_phrase.txt', 'en_dicts/cn_en.txt',
          'local-native-learning.tsv', 'cloud-learning.tsv', 'voice-local/keyboard.tsv',
          'selection-learning', FILE)
SCHEMA = b'voice-keyboard-index-1'
MAX_BYTES = 32 << 20


def _cache_file():
    runtime = os.getenv('XDG_RUNTIME_DIR')
    if not runtime or not os.path.isabs(runtime):
        return None
    directory = Path(runtime) / 'gboard-local-voice'
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        return None
    return directory / 'keyboard-index.json'


def _fingerprint(root):
    digest = hashlib.sha256(SCHEMA + bytes(root.resolve()))
    for p in [Path(__file__).with_name('terms.tsv'), *(root / entry for entry in INPUTS)]:
        try:
            s = p.stat()
        except FileNotFoundError:
            digest.update(b'-')
            continue
        digest.update(str((s.st_dev, s.st_ino, s.st_mtime_ns, s.st_ctime_ns, s.st_size)).encode())
    return digest.hexdigest().encode()


def _restore(path, sig, small):
    if not path.exists() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
        return None
    with path.open('rb') as f:
        if f.readline(66) != sig + b'\n':
            return None
        check = f.readline(66)
        data = f.read(MAX_BYTES)
    if check != hashlib.sha256(data).hexdigest().encode() + b'\n':
        return None
    exact, phonetic, hot = json.loads(data)
    if not all(isinstance(d, dict) for d in (exact, phonetic, hot)):
        return None
    small.exact, small.phonetic, small.hot = exact, phonetic, hot
    return small


def _write(path, sig, lex):
    # Only dictionary lookups, no mishearing map or user transcripts. The
    # canonical personal word list is always read fresh before checking the index.
    data = json.dumps([lex.exact, lex.phonetic, {k: lex.hot[k] for k in lex.hotwords() if k in lex.hot}],
                      ensure_ascii=False, separators=(',', ':')).encode()
    if len(data) + 130 > MAX_BYTES:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(sig + b'\n' + hashlib.sha256(data).hexdigest().encode() + b'\n' + data)
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def prepare(root, publish, technical=None):
    """Publish complete snapshots only. Never wait for rebuilds on the audio thread."""
    try:
        sig = _fingerprint(root)
    except OSError:
        sig = None
    local = Lexicon(root, with_keyboard=False, technical=technical)
    publish(local)
    full = copy.copy(local)
    path = None
    try:
        path = _cache_file() if sig else None
        if path is not None:
            restored = _restore(path, sig, full)
            if restored is not None:
                publish(restored)
                return
    except (ValueError, OSError, TypeError, RecursionError):
        path = None
    # Do not mutate a snapshot that the decoder might be using for hotwords.
    full.exact = local.exact.copy()
    full.hot = local.hot.copy()
    full.phonetic = copy.deepcopy(local.phonetic)
    full.include_keyboard(root)
    publish(full)
    if path is not None:
        try:
            if _fingerprint(root) == sig:
                _write(path, sig, full)
        except OSError:
            pass
