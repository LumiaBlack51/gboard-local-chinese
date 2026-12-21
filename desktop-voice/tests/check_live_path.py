"""Private Fcitx + actual pw-record. No desktop input or audio.

Run /usr/bin/python3 -B tests/check_live_path.py, optionally with --npu.
--long pauses 32 seconds between utterances. --long 125 also crosses the
old two-minute Fcitx recording watchdog. Both cases require a manual stop.
"""
import argparse
import json
from pathlib import Path
import time

from check_addon import private_fcitx, wait, wait_for
from check_pipewire import virtual_source, stereo_file, child, output, SOURCE


def recording(env):
    return 'pw-record:input_' in output(env, 'pw-link', '-l')


def start(s, env, report, *, tap):
    s.panels.clear()
    s.commits.clear()
    report.unlink(missing_ok=True)
    assert s.key()
    if tap:
        wait(.1)
        assert s.key(up=True)
    wait_for(lambda: recording(env))
    assert not s.commits


def pause(s, env, seconds):
    """Keep pumping private D-Bus events, including during multi-minute pauses."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        wait(min(1, max(0, deadline - time.monotonic())))
        assert not s.commits, 'Silence committed an unfinished utterance'
        assert recording(env), 'Silence closed the private microphone'


def play(s, env, path, *, hold=False):
    # The player has no automatic routes. Only link it to the virtual source
    # checked by virtual_source() in a separate PipeWire runtime directory.
    before = len(s.panels)
    with child(['pw-play', '--target=0', path], env) as player:
        wait_for(lambda: 'pw-play:output_FR' in output(env, 'pw-link', '-o'))
        for ch in ('FL', 'FR'):
            output(env, 'pw-link', 'pw-play:output_' + ch, SOURCE + ':input_' + ch)
        started = time.monotonic()
        while player.poll() is None:
            assert time.monotonic() - started < 10
            wait(.04)
            if hold and time.monotonic() - started > .5:
                # Exercise keyboard backends that represent key repeats as
                # unmarked release/press pairs while the physical key is held.
                assert s.key(up=True) and s.key()
            assert not s.commits
        assert player.returncode == 0
    wait(.15)
    assert any('▮' in str(p[2]) for p in s.panels[before:]), 'Missing input levels'
    if env['GBOARD_VOICE_BACKEND'] != 'qwen':
        assert any('第一' in str(p[0]) for p in s.panels[before:]), 'Missing partial speech'
    assert not s.commits and recording(env)


def verify(s, report, children, *, tap, npu, minimum_ms, qwen=False):
    start_time = time.monotonic()
    if tap:
        assert s.key(0xff0d, 0)  # Enter ends the tap session.
    else:
        assert s.key(up=True)
    wait_for(lambda: len(s.commits) == 1, timeout=8)
    ms = round((time.monotonic() - start_time) * 1000)
    wait_for(lambda: not children.read_text().strip(), timeout=6)
    signal = json.loads(report.read_text())
    assert signal['mode'] == ('tap' if tap else 'hold'), signal
    assert signal['audio_ms'] >= minimum_ms and signal['result'] == 'recognized', signal
    assert len(s.commits) == 1, s.commits
    parts = s.commits[0].lower().split('第一')
    assert len(parts) == (3 if tap else 2), s.commits
    if qwen:
        assert signal['encoder'] == 'qwen-npu' and signal['npu'] == 'ok', signal
        assert all('第二' in part for part in parts[1:]), s.commits
        assert any('CPU + NPU' in str(panel[2]) for panel in s.panels)
    else:
        assert all('always' in part for part in parts[1:]), s.commits
    if npu:
        # Whisper has a separate 30 s input limit. The streaming Zipformer
        # encoder must stay on the NPU throughout either scenario.
        assert signal['encoder'] == 'npu', signal
        if not tap:
            assert signal['npu'] == 'ok', signal
        assert any('CPU + NPU' in str(panel[2]) for panel in s.panels)
    print('PASS', 'tap + two phrases + Enter' if tap else 'inverted audio + hold + release',
          'stop to single commit ms', ms, signal, flush=True)


def check(s, voice, env, gap, npu):
    runtime = Path('/proc', str(s.pid), 'cwd').resolve() / 'run'
    report = runtime / 'gboard-local-voice/last.json'
    children = Path(f'/proc/{s.pid}/task/{s.pid}/children')

    # Neither the initial seven-second wait nor a mid-sentence pause may end
    # a tap session. Nothing should reach the target until Enter is pressed.
    path = stereo_file(voice, False)
    start(s, env, report, tap=True)
    pause(s, env, 7.6)
    play(s, env, path)
    pause(s, env, gap)
    play(s, env, path)
    verify(s, report, children, tap=True, npu=npu, qwen=env['GBOARD_VOICE_BACKEND'] == 'qwen', minimum_ms=(gap + 17) * 1000)

    # A long press keeps its original release-to-submit behavior.
    path = stereo_file(voice, True)
    start(s, env, report, tap=False)
    play(s, env, path, hold=True)
    verify(s, report, children, tap=False, npu=npu, qwen=env['GBOARD_VOICE_BACKEND'] == 'qwen', minimum_ms=5000)

    # Cancel after an internal segment boundary to catch stale delayed commits.
    start(s, env, report, tap=True)
    play(s, env, path)
    pause(s, env, 2.8)
    assert s.key(0xff1b, 0)  # Escape
    wait_for(lambda: not children.read_text().strip())
    wait(.6)
    assert not s.commits and not recording(env)
    print('PASS Escape discards speech after a pause', flush=True)

    # A second trigger ends the tap. Silence must not invent text or submit.
    start(s, env, report, tap=True)
    pause(s, env, 2.8)
    s.speak()
    wait_for(lambda: not children.read_text().strip(), timeout=6)
    wait(.6)
    signal = json.loads(report.read_text())
    assert signal['result'] == 'silent' and signal['peak'] == 0, signal
    assert not s.commits and not recording(env)
    print('PASS manual stop on pure silence, no text', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--npu', action='store_true')
    mode.add_argument('--qwen', action='store_true')
    parser.add_argument('--addon', type=Path)
    parser.add_argument('--launcher', type=Path)
    parser.add_argument('--long', type=int, nargs='?', const=32, metavar='SECONDS',
                        help='pause for at least 31 s between phrases (default 32, try 125)')
    args = parser.parse_args()
    if args.long is not None and args.long < 31:
        parser.error('--long needs at least 31 seconds')
    base = Path.home() / '.local/share/gboard-local-voice'
    conf = args.addon or Path.home() / '.local/share/fcitx5/addon/localvoice.conf'
    with virtual_source(base) as (voice, env):
        (voice / 'bin').symlink_to(args.launcher.resolve().parent if args.launcher else base / 'bin')
        for lib in base.glob('intel-npu-*'):
            (voice / lib.name).symlink_to(lib)
        if (base / 'cache').is_dir():
            (voice / 'cache').symlink_to(base / 'cache')
        env['GBOARD_VOICE_BACKEND'] = 'npu' if args.npu else 'cpu'
        env['GBOARD_VOICE_ENCODER'] = 'npu' if args.npu or args.qwen else 'cpu'
        if args.qwen:
            env['GBOARD_VOICE_BACKEND'] = 'qwen'
            env['GBOARD_VOICE_TECH_INDEX'] = str(base / 'technical/index.json')
        # Fcitx receives its own HOME, XDG_RUNTIME_DIR and session D-Bus. Its
        # PIPEWIRE_RUNTIME_DIR remains the vetted, device-free graph above.
        with private_fcitx(conf, voice, env) as s:
            check(s, voice, env, args.long or 3, args.npu)


if __name__ == '__main__':
    main()
