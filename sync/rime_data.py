"""Portable Rime text snapshots and local aggregates. Never open live LevelDB."""
import hashlib
import os
from pathlib import Path
import re
import tempfile
from common import parse_learning, valid_word, MAX_BYTES

def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.'+path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)

def snapshot(path, data):
    atomic(path, ('# snapshot '+hashlib.sha256(data).hexdigest()+'\n').encode()+data)

def rime_learning(root):
    result = {}
    installation = root/'installation.yaml'
    match = re.search(r'''^installation_id:\s*["']?([a-zA-Z0-9][a-zA-Z0-9_.-]{0,127})["']?\s*$''', installation.read_text('utf-8'), re.M) if installation.exists() else None
    if not match: return result
    for path in (root/'sync'/match[1]).glob('rime_ice.userdb.txt'):
        if path.stat().st_size > MAX_BYTES: raise ValueError('Rime snapshot too large')
        for line in path.read_text('utf-8').splitlines():
            fields = line.split('\t')
            if len(fields) != 3 or line.startswith('#'): continue
            code, word, stats = fields
            count = re.search(r'(?:^| )c=([0-9]+)(?: |$)', stats)
            code = re.sub(r"[\s'’]", '', code.lower()).replace('ü', 'v').replace('u:', 'v')
            if count and int(count[1]) > 0 and valid_word(word) and re.fullmatch('[a-z]{1,128}', code):
                key = (word, code)
                result[key] = (max(result.get(key, (0,0))[0], min(1000000, int(count[1]))), 0)
    return result

def _selection_copy(path, code):
    # A legacy .new file may still be open, or move between listing and read.
    # Validate the whole copy before any row can affect this device's totals.
    for _ in range(2):
        try:
            rows = parse_learning(path.read_bytes(), comments=False)
            if rows and all(reading == code for _, reading in rows):
                return rows
        except (OSError, ValueError):
            continue
    return {}

def local_learning(root, native=None, pending=None):
    result = dict(rime_learning(root) if native is None else native)
    copies = {}
    for path in (root/'selection-learning').glob('*.tsv*'):
        match = re.fullmatch(r'([a-z]{1,128})\.tsv(?:\.(?:new|old))?', path.name)
        if match:
            copies.setdefault(match[1], []).append(path)
    for code, paths in copies.items():
        recovered = False
        for path in paths:
            for key, (count, stamp) in _selection_copy(path, code).items():
                previous = result.get(key, (0,0))
                result[key] = (max(previous[0], count), max(previous[1], stamp))
                recovered = True
        if not recovered and pending is not None:
            pending.add(code)
    return result

def local_words(root, native=None):
    result = {key:min(1000000,100+value[0]) for key,value in (rime_learning(root) if native is None else native).items()}
    custom = root/'custom_phrase.txt'
    if custom.exists():
        for line in custom.read_text('utf-8-sig').splitlines():
            if line.startswith('#'): continue
            fields = line.split('\t')
            if len(fields) not in (2,3): continue
            word, code = fields[:2]
            if valid_word(word) and re.fullmatch('[a-z]{1,128}', code): result[(word,code)] = max(result.get((word,code),0),100)
    return result
