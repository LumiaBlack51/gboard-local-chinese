"""Client-only encrypted exchange. Never upload peer data, local keys or editor text."""
import base64
import hashlib
import os
import re

from rime_data import atomic

PREFIX = b'# voice\t'
AAD = b'gboard-voice-edits-v1'
MAX_PLAIN = 1 << 20
TAG = r'(?:-|[0-9a-f]{16}(?:,[0-9a-f]{16}){0,8})'
TERM = r'[a-zA-Z\u3400-\u9fff]+(?: [a-zA-Z\u3400-\u9fff]+){0,3}'
ROW = re.compile(fr'([0-9a-f]{{64}})\t({TERM})\t([0-3])\t({TERM})\t({TAG})\t({TAG})')


def check(data):
    if len(data) > MAX_PLAIN or not data.startswith(b'V1\n') or not data.endswith(b'\n'):
        raise ValueError('bad voice snapshot')
    lines = data[3:-1].decode().split('\n') if len(data) > 3 else []
    if len(lines) > 2048:
        raise ValueError('too many corrections')
    for line in lines:
        m = ROW.fullmatch(line)
        if (not m or max(len(m[2]),len(m[4])) > 28 or m[2] == m[4]
                or (m[5] == '-' and m[6] == '-')):
            raise ValueError('invalid correction')
    return lines


def upload(root):
    folder = root/'voice-local'
    key = folder/'sync.key'
    if not key.is_file() or (folder/'sync.off').exists():
        return b''
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    data = bytearray(b'V1\n')
    path = folder/'edits.tsv'
    if path.is_file():
        if path.is_symlink() or path.stat().st_size > MAX_PLAIN:
            raise ValueError('invalid edits file')
        header, _, body = path.read_bytes().partition(b'\n')
        if header != b'# snapshot '+hashlib.sha256(body).hexdigest().encode():
            raise ValueError('edits checksum')
        first,*records = body.decode().splitlines()
        salt = first.removeprefix('# ')
        if len(salt) != 64:  # Older desktop-only BLAKE2 contexts stay local.
            return b''
        for row in records:
            word, _, score, heard, left, right = row.split('\t')
            if any(c.isdigit() for c in word+heard):
                continue
            data.extend(('\t'.join((salt,word,score,heard,left,right))+'\n').encode())
    check(data)
    nonce = os.urandom(12)
    ciphertext = AESGCM(key.read_bytes()).encrypt(nonce,bytes(data),AAD)
    return PREFIX+base64.b64encode(nonce+ciphertext)+b'\n'


def receive(root, response):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    folder = root/'voice-local'
    cipher = AESGCM((folder/'sync.key').read_bytes())
    rows = set()
    for line in response.splitlines():
        if not line.startswith(PREFIX):
            continue
        blob = base64.b64decode(line[len(PREFIX):],validate=True)
        rows.update(check(cipher.decrypt(blob[:12],blob[12:],AAD)))
    if len(rows) > 8192:
        raise ValueError('too many peer corrections')
    atomic(folder/'peers.tsv', ''.join(r+'\n' for r in sorted(rows)).encode())
    return len(rows)
