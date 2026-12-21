#!/usr/bin/python3
"""Exercise the actual push-to-talk path, using a pipe fed by an official test file."""
import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

from check_addon import private_fcitx, wait_for

RECORDER = r'''#!/usr/bin/python3 -B
from pathlib import Path
import os, time, wave, sys
from array import array

home = Path(os.environ['GBOARD_VOICE_HOME'])
with wave.open(str(home / 'models/mixed.wav'), 'rb') as f:
    start = time.monotonic()
    (home / 'started').touch()
    while data := f.readframes(800):
        assert '--channels=2' in sys.argv
        os.write(1, array('h', (v for sample in array('h', data) for v in (sample, sample))).tobytes())
        time.sleep(max(0, start + f.tell()/16000 - time.monotonic()))
(home / 'end').touch()
time.sleep(4)
'''


def main():
    base = Path.home() / '.local/share/gboard-local-voice'
    p = argparse.ArgumentParser()
    p.add_argument('--addon', type=Path, default=Path.home() / '.local/share/fcitx5/addon/localvoice.conf')
    p.add_argument('--launcher', type=Path, default=base / 'bin/voice-worker')
    p.add_argument('--verify-npu', action='store_true')
    args = p.parse_args()
    conf = args.addon.resolve()
    with tempfile.TemporaryDirectory() as directory:
        voice = Path(directory)
        sandbox = voice / 'path'
        sandbox.mkdir()
        # The process handling speech sees only the required helper programs and our
        # synthetic audio source. No real pw-record exists in its search path.
        for name in ('setpriv', 'readlink', 'cat', 'grep', 'dirname', 'stdbuf'):
            (sandbox / name).symlink_to(shutil.which(name))
        source = sandbox / 'pw-record'
        source.write_text(RECORDER)
        source.chmod(0o700)
        (voice / 'bin').mkdir()
        (voice / 'venv').symlink_to(base / 'venv')
        (voice / 'models').symlink_to(base / 'models')
        for path in base.glob('intel-npu-*'):
            (voice / path.name).symlink_to(path)
        if (base / 'cache').is_dir():
            (voice / 'cache').symlink_to(base / 'cache')
        if args.verify_npu:
            (voice / 'encoder').write_text('npu\n')
        (voice / 'backend').write_text('npu\n')
        program = voice / 'bin/voice-worker'
        program.write_text('#!/bin/sh\nexport PATH="$GBOARD_VOICE_HOME/path"\nexec "' + str(args.launcher.resolve()) + '"\n')
        program.chmod(0o700)
        with private_fcitx(conf, voice) as s:
            start = time.monotonic()
            assert s.key()
            wait_for(lambda: (voice / 'started').exists())
            started = time.monotonic()
            wait_for(lambda: (voice / 'end').exists(), 8)
            assert not s.commits
            assert any('这是' in str(p[0]) for p in s.panels)
            s.panels.clear()
            released = time.monotonic()
            assert s.key(up=True)
            wait_for(lambda: any('Tab' in str(p[3]) for p in s.panels), 4)
            preview = time.monotonic()
            wait_for(lambda: len(s.commits) == 1)
            end = time.monotonic()
            assert '第一' in s.commits[0] and 'always' in s.commits[0].lower(), s.commits
            wait_for(lambda: not Path(f'/proc/{s.pid}/task/{s.pid}/children').read_text().strip())
            runtime = Path('/proc', str(s.pid), 'cwd').resolve() / 'run'
            report = json.loads((runtime / 'gboard-local-voice/last.json').read_text())
            assert report['audio_ms'] >= 5000 and report['result'] == 'recognized', report
            if args.verify_npu:
                assert report['npu'] == 'ok' and report['encoder'] == 'npu', report
            print('Signal and backend:', report)
            print('PASS  Private Fcitx, simulated audio, real ASR, auto commit, cleanup')
            print('Press to simulated audio %.0f ms, release to preview %.0f ms, release to commit %.0f ms' %
                  ((started-start)*1000, (preview-released)*1000, (end-released)*1000))


if __name__ == '__main__':
    main()
