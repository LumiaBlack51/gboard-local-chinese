"""Regression for installed Fcitx worker, without editor, mic or user dictionary."""
from pathlib import Path
import argparse
import os
import subprocess
import tempfile
import wave

from compare_asr import corpus, NPU_BUSY
from qwen_multi import recordings
from worker.qwen import possible_echo
from worker.technical import open_index


def run(directory, base):
    data = corpus(directory, base)
    _, problem = next(recordings(data))
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        env = dict(PATH='/usr/bin:/bin', LANG='C.UTF-8', HOME=temp, XDG_RUNTIME_DIR=temp,
                   GBOARD_VOICE_HOME=str(base), GBOARD_VOICE_RIME=temp, GBOARD_VOICE_LEVELS='1')
        wav = root / 'joined.wav'
        with wave.open(str(wav), 'wb') as f:
            f.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            f.writeframes(problem)
        before = int(NPU_BUSY.read_text())
        # A decision queued in advance allows the worker to exit and has
        # no learning side effects. No events go to desktop Fcitx.
        child = subprocess.run([base / 'bin/voice-worker', '--wav', wav], input='accept\t0\n',
                               text=True, capture_output=True, env=env, timeout=18, check=True)
        lines = child.stdout.splitlines()
        assert 'backend\tok' in lines, lines
        assert int(NPU_BUSY.read_text()) > before
        raw, primary, *choices = next(l.split('\t')[1:] for l in lines if l.startswith('final\t'))
        hints = open_index().hotwords[:32]
        assert not possible_echo(raw, hints) and not possible_echo(primary, hints)
        assert not any(possible_echo(l, hints) for l in lines if l.startswith('partial\t'))
        assert 'I2C' in primary and 'parse tree' in primary.lower() and 'MQTT' in primary, primary
        assert any(possible_echo(c, hints) for c in choices)
        assert not (root / 'voice-local/edits.tsv').exists()
        assert not (root / 'voice-terms.tsv').exists()
        print('PASS installed model, prompt echo retry, one review, no learning:', primary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    run(args.directory, Path.home() / '.local/share/gboard-local-voice')
