#!/usr/bin/python3
"""Private Fcitx -> production Python -> public WAV -> learning -> actual Rime."""
import argparse
from pathlib import Path
import shlex
import sys
import tempfile
import time

from check_addon import private_fcitx, wait, wait_for
from check_rime import data, RimeHost, SOURCE
from worker.vocabulary import personal


def check(conf, home, launcher):
    with tempfile.TemporaryDirectory(prefix='voice-pipeline-') as folder:
        root = Path(folder)
        data(root / 'stock')
        voice = root / 'service'
        (voice / 'bin').mkdir(parents=True)
        for name in ('models', 'venv'):
            (voice / name).symlink_to(home / name)
        worker = voice / 'bin/voice-worker'
        # The public WAV is mandatory: this test cannot fall through to real capture.
        wav = home / 'models/mixed.wav'
        assert wav.is_file()
        worker.write_text('#!/bin/sh\nexec ' + shlex.join([str(launcher), '--wav', str(wav)]) + '\n')
        worker.chmod(0o700)
        with RimeHost(root / 'stock', learning=True) as engine:
            (engine.user / 'voice-local').mkdir(mode=0o700)
            env = {'GBOARD_VOICE_RIME': str(engine.user)}
            with private_fcitx(conf, voice, env) as session:
                def quiet():
                    wait_for(lambda: not Path(
                        f'/proc/{session.pid}/task/{session.pid}/children').read_text().strip())
                start = time.monotonic()
                session.speak()
                wait_for(lambda: len(session.commits) == 1, 10)
                first_ms = (time.monotonic() - start) * 1000
                quiet()
                result = session.commits[0]
                assert 'always' in result.lower() and '第一' in result, result
                assert not personal(engine.user)
                assert any('always' in str(p[0]).lower() for p in session.panels)
                session.panels.clear()
                session.speak()
                assert session.key(0xff09, 0)
                wait_for(lambda: any('记住' in str(p[4]) for p in session.panels), 10)
                wait(.6)
                assert len(session.commits) == 1
                assert session.key(ord('1'), 0)
                wait_for(lambda: len(session.commits) == 2)
                quiet()
                assert session.commits[1] == result
                assert ('always', 'always', 'always') in personal(engine.user)
                assert 'always' in dict(engine.candidates('always', 10))
                # Explicit mishearing, not an automatic rewrite. Verify next-turn correction.
                from worker.words import add
                add(engine.user, 'AlwaysDemo', 'alwaysdemo', 'always always')
                session.speak()
                wait_for(lambda: len(session.commits) == 3, 10)
                quiet()
                assert 'AlwaysDemo' in session.commits[2], session.commits[2]
                words = [w for w, _ in engine.candidates('alwaysdemo', 5)]
                assert 'AlwaysDemo' in words and engine.select(words.index('AlwaysDemo')) == 'AlwaysDemo'
                assert '这是' not in (engine.user / 'voice-terms.tsv').read_text()
                print(f'PASS  WAV, live partials, preview, automatic commit, Term -> Rime, alias -> ASR, exit ({first_ms:.0f} ms incl. decoding 5.1 s WAV and preview)')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    base = Path.home() / '.local/share/gboard-local-voice'
    p.add_argument('--home', type=Path, default=base)
    p.add_argument('--addon', type=Path, default=base / 'share/fcitx5/addon/localvoice.conf')
    p.add_argument('--launcher', type=Path, default=SOURCE / 'bin/voice-worker')
    args = p.parse_args()
    check(args.addon.resolve(), args.home.resolve(), args.launcher.resolve())
