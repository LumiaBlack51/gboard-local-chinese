"""On-device corrections learned from small, user-confirmed edits.

A snapshot contains only the word pair, ranking and local context fingerprints.
Reading this index must never import a recognizer or inspect any application.
"""
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher
import fcntl
import hashlib
import hmac
import os
import re
import tempfile

from .spans import PROTECTED, TOKEN
from .vocabulary import CODE, HAN, readings, spelling

FILE = 'voice-local/edits.tsv'
LIMIT = 2048
AUTO = 2
PARTS = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*|\s+|.", re.S)
TERM = re.compile(r'[A-Za-z\u3400-\u9fff]+(?: [A-Za-z\u3400-\u9fff]+){0,3}')
EDGE = re.compile(r'[^\u3400-\u9fffA-Za-z ]')
TAG = re.compile(r'(?:[0-9a-f]{16})(?:,[0-9a-f]{16}){0,8}')


def _term(value):
    # Numbered initialisms can be chosen from an explicit terminology
    # candidate. _changes still excludes arbitrary numeric edits.
    if re.fullmatch('[A-Z]{1,4}[0-9][A-Z]{1,4}', value):
        return True
    return (1 <= len(value) <= 28 and value == value.strip() and TERM.fullmatch(value)
            and len(re.findall(HAN, value)) <= 6 and len(TOKEN.findall(value)) <= 10
            and not PROTECTED.search(value))


def _normal(text):
    return ' '.join(text.lower().split())


def _embedded(text, pos, length):
    """Do not learn or apply substitutions inside identifiers and paths."""
    return ((pos > 0 and text[pos-1] in '/_@#$=\\-') or
            (pos+length < len(text) and text[pos+length] in '/_@#=\\-('))


def _tag(salt, text):
    if len(salt) == 32:
        return hmac.digest(salt, text.encode(), "sha256")[:8].hex()
    return hashlib.blake2s(text.encode(), key=salt, digest_size=8).hexdigest()


def _side(salt, text, left):
    # Read outward to the nearest punctuation. English words stay intact.
    part = EDGE.split(text)
    tokens = TOKEN.findall((part[-1] if left else part[0]).lower())
    near = (tokens[::-1] if left else tokens)[:9]
    if not near:
        return '-'
    width = 1 if near[0].isascii() else (2 if left else 3)
    head = _tag(salt, 'edge ' + ' '.join(near[:width]))
    pairs = [_tag(salt, a+' '+b) for a, b in zip(near, near[1:])]
    return ','.join([head] + pairs)


def _context(salt, text, start, end):
    return (_side(salt, text[max(0, start-90):start], True),
            _side(salt, text[end:end+90], False))


def _quality(a, b):
    """Require evidence on each available side. An empty side is a boundary."""
    if a == ('-', '-') or b == ('-', '-'):
        return 0
    distance = 0
    for x, y in zip(a, b):
        if x == y:
            continue
        if '-' in (x, y):
            return 0
        l, r = x.split(','), y.split(',')
        if l[0] == r[0]:
            # A shared English neighbour can be a common article. Prefer
            # additional support when both sides have longer context.
            distance += 1
        elif len(set(l[1:]) & set(r[1:])) >= 2:
            distance += 3
        else:
            return 0
    return 5-distance if distance <= 3 else 0


@dataclass
class Record:
    word: str
    code: str
    score: int
    heard: str
    context: tuple
    source: bytes = b""


def _read(root):
    path = root / FILE
    if not path.exists():
        return None, []
    if path.is_symlink() or path.stat().st_size > 1 << 20:
        raise ValueError('改字学习文件异常')
    header, _, data = path.read_bytes().partition(b'\n')
    if header != b'# snapshot ' + hashlib.sha256(data).hexdigest().encode():
        raise ValueError('改字学习文件校验失败')
    first, *lines = data.decode().splitlines()
    salt = bytes.fromhex(first.removeprefix('# '))
    if len(salt) not in (16, 32) or len(lines) > LIMIT:
        raise ValueError('改字学习文件格式错误')
    records = []
    for line in lines:
        word, code, score, heard, left, right = line.split('\t')
        if not (_term(word) and _term(heard) and (not code or CODE.fullmatch(code))
                and score in ('0', '1', '2', '3') and all(
                    s == '-' or TAG.fullmatch(s) for s in (left, right))):
            raise ValueError('改字学习记录格式错误')
        records.append(Record(word, code, int(score), heard, (left, right)))
    return salt, records


@contextmanager
def _transaction(root):
    path = root / FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (path.parent / '.edits.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        salt, records = _read(root)
        salt = salt or os.urandom(32)
        yield salt, records
        if not records:
            path.unlink(missing_ok=True)
            return
        lines = ['# ' + salt.hex() + '\n']
        for row in records[:LIMIT]:
            lines.append('\t'.join([row.word, row.code, str(row.score), row.heard, *row.context])+'\n')
        data = ''.join(lines).encode()
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            try:
                out.write(b'# snapshot ' + hashlib.sha256(data).hexdigest().encode() + b'\n' + data)
                out.flush()
                os.fsync(out.fileno())
                out.close()
                os.replace(out.name, path)
            finally:
                try:
                    os.unlink(out.name)
                except FileNotFoundError:
                    pass


def entries(root):
    _, records = _read(root)
    scores = {}
    for row in records:
        k = row.word, row.code, row.heard
        scores[k] = max(scores.get(k, 0), row.score)
    for fields, score in scores.items():
        yield *fields, score


def forget(root, word):
    with _transaction(root) as (_, records):
        records[:] = [row for row in records if row.word != word]


def clear(root):
    with _transaction(root) as (_, records):
        records.clear()


def _peers(root):
    directory = root/'voice-local'
    path = directory/'peers.tsv'
    if (not (directory/'sync.key').is_file() or (directory/'sync.off').exists()
            or not path.is_file() or path.is_symlink() or path.stat().st_size > 5 << 20):
        return []
    result = []
    for line in path.read_text().splitlines():
        salt, word, score, heard, left, right = line.split('\t')
        if (len(result) >= 8192 or not re.fullmatch('[0-9a-f]{64}',salt)
                or not _term(word) or not _term(heard) or score not in ('0','1','2','3')
                or not all(x == '-' or TAG.fullmatch(x) for x in (left,right))):
            raise ValueError('invalid voice peer')
        result.append(Record(word, '', int(score), heard, (left,right), bytes.fromhex(salt)))
    return result


class Index:
    """A fresh local index plus separate peer snapshots, never re-exported."""
    def __init__(self, root):
        self.aliases = defaultdict(list)
        self.initials = set()
        try:
            self.salt, records = _read(root)
        except (OSError, ValueError):
            return
        try:
            records.extend(_peers(root))
        except (OSError, ValueError):
            pass
        for row in records:
            self.aliases[_normal(row.heard)].append(row)
            self.initials.add(row.heard[0].lower())

    def _quality(self, row, text, start, end):
        return _quality(_context(row.source or self.salt, text, start, end), row.context)

    def declined(self, heard, word, text, start):
        return any(row.word == word and not row.score
                   and self._quality(row,text,start,start+len(heard)) >= 3
                   for row in self.aliases.get(_normal(heard), ()))

    def match(self, heard, text, start):
        options = self.aliases.get(_normal(heard))
        if not options or _embedded(text, start, len(heard)):
            return []
        matches = defaultdict(dict)
        blocked = set()
        for row in options:
            quality = self._quality(row,text,start,start+len(heard))
            if not quality or heard == row.word:
                continue
            if not row.score:
                if quality >= 3:
                    blocked.add(row.word)
                continue
            devices = matches[row.word]
            device = row.source or self.salt
            devices[device] = max(devices.get(device,(0,0,'')),(quality,row.score,row.code))
        ordered = []
        for word, devices in matches.items():
            if word in blocked:
                continue
            quality = max(q for q,_,_ in devices.values())
            score = sum(n for q,n,_ in devices.values() if q >= 3)
            ordered.append((quality,score,word,max(c for _,_,c in devices.values())))
        ordered.sort(reverse=True)
        return [(w,c,len(ordered) == 1 and n >= AUTO and q >= 3)
                for q,n,w,c in ordered[:3]]


def _changes(before, after):
    """Find compact replacements only, excluding append/delete and rewrites."""
    if (before == after or not before or not after or max(len(before), len(after)) > 4096
            or not before.isprintable() or not after.isprintable()):
        return
    a, b = PARTS.findall(before), PARTS.findall(after)
    lo = 0
    while lo < min(len(a), len(b)) and a[lo] == b[lo]:
        lo += 1
    hi = 0
    while hi < min(len(a), len(b))-lo and a[-1-hi] == b[-1-hi]:
        hi += 1
    n, m = len(a)-hi, len(b)-hi
    if lo == n or lo == m or max(n, m)-lo > 128:
        return
    spans = SequenceMatcher(None, a[lo:n], b[lo:m], autojunk=False).get_opcodes()
    if len(spans) > 7 or any(t not in ('equal', 'replace') for t, *_ in spans):
        return
    protected = [[p.span() for p in PROTECTED.finditer(s)] for s in (before, after)]
    for op, i, j, k, l in spans:
        if op != 'replace':
            continue
        old = ''.join(a[lo+i:lo+j])
        new = ''.join(b[lo+k:lo+l])
        heard, word = old.strip(), new.strip()
        start = len(''.join(a[:lo+i])) + len(old)-len(old.lstrip())
        entered = len(''.join(b[:lo+k])) + len(new)-len(new.lstrip())
        if not _term(heard) or not _term(word) or word == heard:
            continue
        if any(u < pos+len(s) and pos < v
               for pos, s, marks in ((start, heard, protected[0]), (entered, word, protected[1]))
               for u, v in marks):
            continue
        # Do not learn segments of paths, identifiers or marked-up source.
        if any(_embedded(text, pos, len(s))
               for text, pos, s in ((before, start, heard), (after, entered, word))):
            continue
        yield start, start+len(heard), word


def _record(root, text, changes, reject=False):
    if not changes:
        return
    chars = readings(root)
    try:
        peers = _peers(root)
    except (OSError, ValueError):
        peers = []
    with _transaction(root) as (salt, records):
        seen = set()
        for start, end, word in changes:
            heard = text[start:end]
            if not _term(heard) or not _term(word):
                continue
            pair = _normal(heard), word
            # Several mentions in the same dictation count as one confirmation.
            context = _context(salt, text, start, end)
            if pair in seen or context == ('-', '-'):
                continue
            seen.add(pair)
            forward, reverse = [], []
            for row in records:
                if (_normal(row.heard) == pair[0] and row.word == word):
                    group = forward
                elif (_normal(row.word) == pair[0] and _normal(row.heard) == _normal(word)):
                    group = reverse
                else:
                    continue
                quality = _quality(context, row.context)
                if quality >= 3:
                    group.append((quality, row))
            remote_reverse = any(_normal(r.heard) == _normal(word) and r.word == heard and r.score
                                 and _quality(_context(r.source,text,start,end),r.context) >= 3 for r in peers)
            if not forward and not reverse and (reject or remote_reverse):
                records.insert(0,Record(word if reject else heard, '', 0,
                                        heard if reject else word, context))
                continue
            if reject or (not forward and reverse):
                # Undoing an automatic replacement stops its next application.
                # Never create the inverse as another unconditional alias.
                for _, row in (forward if reject else reverse):
                    row.score = 0
                continue
            if forward:
                row = max(forward, key=lambda item: item[0])[1]
                records.remove(row)
                row.score = min(3, row.score+1)
            else:
                code = spelling(word, chars)
                if any(ch.isdigit() for ch in word):
                    from .technical import _spelling
                    code = _spelling(word)
                if (not CODE.fullmatch(code) or len(word) == 1 or
                        any(ch not in chars for ch in re.findall(HAN, word))):
                    code = ''
                row = Record(word, code, 1, heard, context)
            records.insert(0, row)


def learn(root, before, after):
    _record(root, before, list(_changes(before, after)))


def feedback(root, text, edits, reject=False):
    _record(root, text, [(e.start, e.end, e.word) for e in edits], reject)
