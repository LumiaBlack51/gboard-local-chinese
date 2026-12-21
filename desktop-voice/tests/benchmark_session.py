"""Measure a full push-to-talk worker with a private PCM pipe. No microphone."""
import argparse
import json
import os
from pathlib import Path
import resource
import selectors
import shutil
import subprocess
import tempfile
import time

from check_realtime import RECORDER


def cpu():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def session(launcher, variant, base, sandbox, runtime):
    for tag in ('started', 'end'):
        (base/tag).unlink(missing_ok=True)
    log = runtime/'gboard-local-voice/last.json'
    log.unlink(missing_ok=True)
    env = dict(HOME=str(base), PATH=str(sandbox), LANG="C.UTF-8", PYTHONDONTWRITEBYTECODE='1',
               XDG_RUNTIME_DIR=str(runtime), GBOARD_VOICE_HOME=str(base),
               GBOARD_VOICE_RIME=str(Path.home()/'.local/share/fcitx5/rime'),
               GBOARD_VOICE_LEVELS='1', GBOARD_VOICE_ENCODER=variant,
               GBOARD_VOICE_BACKEND='npu', OPENVINO_TELEMETRY_OPTOUT='1')
    start_cpu, started = cpu(), time.monotonic()
    first = released = ready = None
    with subprocess.Popen([str(launcher)], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0, cwd=base) as p, selectors.DefaultSelector() as poll:
        poll.register(p.stdout, selectors.EVENT_READ)
        buf = b''
        try:
            while time.monotonic() - started < 16:
                if released is None and (base/'end').exists():
                    released = time.monotonic()
                    p.stdin.write(b'stop\n')
                if not poll.select(.004):
                    continue
                chunk = os.read(p.stdout.fileno(), 8192)
                if not chunk:
                    break
                buf += chunk
                while b'\n' in buf:
                    frame,buf = buf.split(b'\n',1)
                    if frame.startswith(b'partial\t') and first is None:
                        first = time.monotonic()
                    if frame.startswith(b'final\t'):
                        ready = time.monotonic()
                        assert b'always' in frame.lower()
                        time.sleep(.45)
                        p.stdin.write(b'accept\t0\n')
            assert p.wait(timeout=1) == 0 and all((ready, first, released))
        finally:
            if p.poll() is None:
                p.kill()
    used = cpu() - start_cpu
    state = json.loads(log.read_text())
    assert state['result']=='recognized' and state['audio_ms'] >= 5000
    return dict(variant=variant, cpu_ms=round(used*1000),
                first_partial_ms=round((first-started)*1000), release_ms=round((ready-released)*1000),
                whisper=state['npu'], encoder=state.get('encoder','cpu'))


def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('--old', type=Path, help='Optional previous launcher')
    a.add_argument('--launcher',type=Path,default=Path(__file__).resolve().parents[1]/'bin/voice-worker')
    a.add_argument('--rounds',type=int,default=3)
    args=a.parse_args()
    home=Path.home()/'.local/share/gboard-local-voice'
    runtime=Path(os.environ['XDG_RUNTIME_DIR'])
    with tempfile.TemporaryDirectory(dir=runtime) as tmp:
        base=Path(tmp)
        sandbox=base/'fake-bin'
        sandbox.mkdir()
        for name in ['setpriv','stdbuf','readlink','grep','dirname']:
            (sandbox/name).symlink_to(shutil.which(name))
        recorder=sandbox/'pw-record'
        recorder.write_text(RECORDER)
        recorder.chmod(0o700)
        for name in ['models','venv','cache','intel-npu-1.39.1']:
            (base/name).symlink_to(home/name)
        modes=[(args.launcher.resolve(),mode) for mode in ('cpu','npu')]
        if args.old:
            modes.insert(0,(args.old.resolve(),'legacy'))
        for step in range(args.rounds):
            for launcher,mode in modes:
                row=session(launcher,mode,base,sandbox,base)
                print(json.dumps(dict(row, iteration=step+1)),flush=True)
            modes=modes[1:]+modes[:1]


if __name__=="__main__":
    main()
