#!/usr/bin/python3
"""Stage a prepared local Qwen3-ASR bundle or switch the next worker to it."""
import argparse
import os
from pathlib import Path
import shutil
import tempfile

from deploy import atomic

SRC = Path(__file__).resolve().parent
HOME = Path(os.getenv('GBOARD_VOICE_HOME') or '~/.local/share/gboard-local-voice').expanduser()


def stage(root, target):
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        bundle = Path(tmp) / 'qwen-w8'
        bundle.mkdir()
        bank = root / 'text-npu/decoder-w8'
        files = ['head.blob', 'audio/conv.blob', 'audio/encoder.blob',
                 'embedding.npy', 'zero.npy', 'scale.npy', 'freq.npy']
        files += [f'block{i}-{s}.blob' for s in (1, 160) for i in range(0, 28, 7)]
        for name in files:
            source = bank / name
            if not source.is_file() or not source.stat().st_size:
                raise ValueError(name)
            dest = bundle / name
            dest.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, dest)
        shutil.copytree(root / 'models/qwen/tokenizer', bundle / 'tokenizer')
        deps = root / 'qprobe/deps'
        for name in ('tokenizers', 'tokenizers-0.22.2.dist-info'):
            shutil.copytree(deps / name, bundle / 'deps' / name)
        if any(p.is_symlink() for p in bundle.rglob('*')):
            raise ValueError('Bundle must be self-contained')
        bundle.rename(target)


def enable(home):
    if not (home / 'models/qwen-w8/head.blob').is_file():
        raise FileNotFoundError('先准备本机模型')
    for name in ['worker/qwen.py', 'worker/qwen_npu.py', 'worker/technical.py',
                 'worker/recognize.py', 'worker/session.py', 'bin/voice-worker']:
        atomic(home / name, (SRC / name).read_bytes(), 0o700 if name.startswith('bin/') else 0o600)
    atomic(home / 'backend', b'qwen\n')


if __name__ == '__main__':
    os.umask(0o077)
    args = argparse.ArgumentParser(description=__doc__)
    modes = args.add_mutually_exclusive_group(required=True)
    modes.add_argument('--stage', type=Path)
    modes.add_argument('--enable', action='store_true')
    modes.add_argument('--zipformer', action='store_true')
    opts = args.parse_args()
    if opts.stage:
        stage(opts.stage, HOME / 'models/qwen-w8')
    elif opts.enable:
        enable(HOME)
    else:
        atomic(HOME / 'backend', b'npu\n')
