#!/usr/bin/python3
"""Exercise the module against a private Fcitx instance and synthetic worker.

Run /usr/bin/python3 -B check_addon.py --addon /path/to/localvoice.conf.
No desktop D-Bus address, display, live Rime database or microphone is used.
"""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

SUPER = 1 << 6  # XKB Mod4

PROFILE = """[Groups/0]
Name=Voice test
Default Layout=us
DefaultIM=rime
[Groups/0/Items/0]
Name=keyboard-us
[Groups/0/Items/1]
Name=rime
[GroupOrder]
0=Voice test
"""

FAKE_WORKER = r'''#!/usr/bin/python3 -B
import os
from pathlib import Path
import sys
import time

root = Path(os.environ['GBOARD_VOICE_HOME'])

def log(event):
    with (root / 'events').open('a') as stream:
        print(event, file=stream)

assert os.environ.get('GBOARD_VOICE_LEVELS') == '1'
assert os.environ.get('GBOARD_VOICE_RETRY') == '1'
log('started')
mode = (root / 'mode').read_text().strip()
if mode == 'crash':
    sys.stdout.write('par')  # truncated frame must not leak into a retry
    sys.exit(1)
if mode == 'hang':
    time.sleep(20)
if mode == 'lost-input':
    print('level\t0')
    print('error\t读取麦克风失败', flush=True)
    sys.exit(0)
if mode == 'stop-error':
    for command in sys.stdin:
        if command.strip() == 'stop':
            print('error\t录音太短', flush=True)
            break
    sys.exit(0)
if mode == 'error':
    print('error\t识别报错', flush=True)
    sys.exit(0)
if mode == 'meter':
    print('level\t0', flush=True)
    time.sleep(.09)
if mode not in ('confirm', 'wait-tap'):
    print('partial\t开始了', flush=True)
if mode == 'meter':
    print('level\t3', flush=True)
if mode == 'decoder-retry':
    print('retry\t1/2')
    print('level\t4', flush=True)
for line in sys.stdin:
    log(line.strip())
    if line.strip() == 'tap':
        if mode == 'wait-tap':
            print('level\t4')
            print('partial\t松开后说话', flush=True)
        elif mode == 'long':
            print('segment\t第一段语音', flush=True)
        continue
    if line.strip() != 'stop':
        break
    if mode == 'decoder-retry':
        print('retry\t2/2', flush=True)
        time.sleep(.1)
    print('backend\tok')
    if mode == 'confirm':
        print('confirm\t备选文字', flush=True)
    elif mode == 'plain':
        print('final\t中文\t中文', flush=True)
    elif mode == 'malformed':
        print('final\t', flush=True)
    elif mode == 'long':
        prefix = '这是一段长语音' * 6000
        print('final\t' + prefix + '旧字\t' + prefix + '新字', flush=True)
    else:
        print("term\tOpenVINO")
        print("term\tFCITX")
        print("final\t句子\t新句子\t新候选\t第二句", flush=True)
'''


def wait(seconds):
    loop = GLib.MainLoop()

    def finish():
        loop.quit()
        return False

    GLib.timeout_add(max(1, round(seconds * 1000)), finish)
    loop.run()


def wait_for(condition, timeout=3.0):
    until = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= until:
            raise AssertionError('Timed out waiting for private Fcitx test')
        wait(.01)


class Session:
    def __init__(self, bus, voice_home, pid):
        self.voice_home = voice_home
        self.pid = pid
        name = 'org.fcitx.Fcitx5'
        wait_for(lambda: bus.name_has_owner(name))
        self.controller = dbus.Interface(bus.get_object(name, '/controller'),
                                         'org.fcitx.Fcitx.Controller1')
        manager = dbus.Interface(bus.get_object(name, '/org/freedesktop/portal/inputmethod'),
                                 'org.fcitx.Fcitx.InputMethod1')
        path, _ = manager.CreateInputContext([('program', 'localvoice-test'), ('display', 'test:')])
        self.ic = dbus.Interface(bus.get_object(name, path), 'org.fcitx.Fcitx.InputContext1')
        self.commits = []
        self.panels = []
        self.ic.connect_to_signal('CommitString', lambda text: self.commits.append(str(text)))
        self.ic.connect_to_signal('UpdateClientSideUI', lambda *args: self.panels.append(args))
        self.ic.FocusIn()
        self.normal_flags = (1 << 39) | 2 | 16
        self.ic.SetCapability(self.normal_flags)
        self.controller.SetCurrentIM('rime')
        # Wait for isolated Rime deployment and clear the probe composition.
        wait_for(lambda: self.key(ord('n'), 0), timeout=15.0)
        self.key(0xff1b, 0)
        wait(.08)
        self.commits.clear()
        self.panels.clear()

    def key(self, sym=118, state=SUPER, up=False):
        return bool(self.ic.ProcessKeyEvent(sym, 0, state, up, 0))

    def tap(self):
        assert self.key(), 'Trigger key was not handled'
        assert self.key(up=True), 'Trigger release was not handled'

    def enter(self, sym=0xff0d):
        assert self.key(sym, 0), 'Voice confirmation was not handled'
        assert self.key(sym, 0, True), 'Voice confirmation release leaked'

    def speak(self):
        """Emulate a tap, recording, and manually ending with Enter."""
        self.tap()
        wait(.09)
        self.enter()


@contextmanager
def private_fcitx(conf: Path, voice_home: Path | None = None, extra_env: dict | None = None,
                  prepare=None):
    """Run a private bus. A supplied voice_home must contain bin/voice-worker."""
    DBusGMainLoop(set_as_default=True)
    with tempfile.TemporaryDirectory(prefix='fcitx-localvoice-') as folder:
        root = Path(folder)
        data = root / 'data/fcitx5'
        config = root / 'config/fcitx5'
        (root / 'run').mkdir(mode=0o700)
        (data / 'addon').mkdir(parents=True)
        (data / 'rime').mkdir()
        config.mkdir(parents=True)
        (config / 'profile').write_text(PROFILE)
        (data / 'rime/default.custom.yaml').write_text('patch:\n  schema_list:\n    - schema: luna_pinyin\n')
        shutil.copyfile(conf, data / 'addon/localvoice.conf')
        if prepare is not None:
            prepare(data)
        if voice_home is None:
            voice_home = root / 'voice'
            (voice_home / 'bin').mkdir(parents=True)
            (voice_home / 'mode').write_text('correct')
            (voice_home / 'events').touch()
            worker = voice_home / 'bin/voice-worker'
            worker.write_text(FAKE_WORKER)
            worker.chmod(0o700)
        env = {'PATH': os.defpath, 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
               **(extra_env or {}), 'HOME': folder, 'TMPDIR': folder,
               'XDG_RUNTIME_DIR': str(root / 'run'), 'XDG_CONFIG_HOME': str(root / 'config'),
               'XDG_DATA_HOME': str(root / 'data'), 'GBOARD_VOICE_HOME': str(voice_home.resolve())}
        with subprocess.Popen(['dbus-daemon', '--session', '--nofork', '--print-address=1'],
                              stdout=subprocess.PIPE, text=True, cwd=root, env=env) as daemon:
            try:
                address = daemon.stdout.readline().strip()
                assert address.startswith('unix:'), 'No private bus'
                env['DBUS_SESSION_BUS_ADDRESS'] = address
                command = ['fcitx5', '--keep', '--disable', 'all', '--enable',
                           'keyboard,rime,dbus,dbusfrontend,localvoice']
                if prepare is not None:
                    # Discover the installed module on startup without forcing it on.
                    command = ['fcitx5', '--keep', '--disable',
                               'wayland,waylandim,xcb,xim,classicui,kimpanel,notifications,notificationitem,ibusfrontend']
                with subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL) as server:
                    bus = dbus.bus.BusConnection(address)
                    try:
                        session = Session(bus, voice_home, server.pid)
                        yield session
                        session.ic.DestroyIC()
                    finally:
                        bus.close()
                        server.terminate()
            finally:
                daemon.terminate()


def check_startup(s):
    mode = s.voice_home / 'mode'
    log = s.voice_home / 'events'
    children = Path(f'/proc/{s.pid}/task/{s.pid}/children')

    def events():
        return log.read_text().splitlines()

    def panel(label):
        return any(label in str(p[2]) for p in s.panels)

    def begin(name, *, hold=False):
        wait_for(lambda: not children.read_text().strip())
        log.write_text('')
        mode.write_text(name)
        s.commits.clear()
        s.panels.clear()
        if hold:
            assert s.key()
        else:
            s.tap()

    # Missing executable, early EOF and startup timeout all recover without
    # another shortcut. A tap during backoff must reach the replacement once.
    program = s.voice_home / 'bin/voice-worker'
    for name in ('missing', 'crash', 'hang'):
        if name == 'missing':
            program.chmod(0o600)
        begin(name)
        wait_for(lambda: panel('正在重试 1/2'), timeout=4)
        assert not panel('正在听')
        mode.write_text('wait-tap')
        program.chmod(0o700)
        wait_for(lambda: panel('正在听'))
        expected = ([] if name == 'missing' else ['started']) + ['started', 'tap']
        assert events() == expected and not s.commits
        s.enter()
        wait_for(lambda: events() == expected + ['stop', 'accept\t0'] and s.commits == ['新句子'])

    # The key hold spans both attempts. Starting over must not turn a
    # release after 400 ms into a tap, or clear a pending Tab decision.
    begin('error', hold=True)
    wait_for(lambda: panel('正在重试 1/2'))
    mode.write_text('plain')
    assert s.key(0xff09, 0)
    wait(.46)
    assert s.key(up=True)
    wait_for(lambda: any('原文' in str(p[4]) for p in s.panels))
    wait(.25)
    assert events() == ['started', 'started', 'stop'] and not s.commits
    s.enter()
    wait_for(lambda: s.commits == ['中文'])

    # A live decoder can recover after the first level or after Enter.
    # Neither case starts another microphone or commits an earlier partial.
    begin('decoder-retry')
    wait_for(lambda: panel('正在重试识别 1/2') and events() == ['started', 'tap'])
    assert not s.panels[-1][0]
    s.enter()
    wait_for(lambda: panel('正在重试识别 2/2'))
    wait_for(lambda: s.commits == ['新句子'] and events()[-1] == 'accept\t0')
    assert events() == ['started', 'tap', 'stop', 'accept\t0']

    for action in ('esc', 'focus', 'password', 'enter', 'trigger', 'release'):
        begin('error', hold=action == 'release')
        wait_for(lambda: panel('正在重试 1/2'))
        wait(.08)
        if action == 'esc':
            assert s.key(0xff1b, 0)
        elif action == 'focus':
            s.ic.FocusOut()
            s.ic.FocusIn()
        elif action == 'password':
            s.ic.SetCapability(8)
            s.ic.SetCapability(s.normal_flags)
        elif action == 'enter':
            s.enter()
        elif action == 'trigger':
            s.tap()
        else:
            assert s.key(state=SUPER | (1 << 31)) and s.key(up=True)
        wait(.35)
        assert events() == ['started'] and not s.commits, action

    for name, label in [('lost-input', '读取麦克风失败'), ('stop-error', '录音太短'),
                        ('error', '识别报错')]:
        begin(name)
        if name == 'stop-error':
            wait(.1)
            s.enter()
        wait_for(lambda: panel(label))
        wait(.35)
        assert events() == ['started'] * (3 if name == 'error' else 1)
        assert panel('正在重试 2/2') == (name == 'error')
        assert not s.commits
        assert s.key(0xff1b, 0)
    wait_for(lambda: not children.read_text().strip())
    print('PASS  Startup recovery, bounded retries, cancellation, no restart after input or stop')


def check(s):
    def events():
        return (s.voice_home / 'events').read_text().splitlines()

    def mode(name):
        (s.voice_home / 'mode').write_text(name)

    def preview():
        s.panels.clear()
        s.speak()
        wait_for(lambda: any('已校正' in str(p[2]) for p in s.panels))

    mode('meter')
    assert not s.key(state=12), 'Old Ctrl+Alt+V shortcut still consumed'
    s.key(state=12, up=True)
    assert not events()
    assert s.key() and s.key() and s.key(state=SUPER | (1 << 31))
    wait_for(lambda: any('声音很小' in str(p[2]) for p in s.panels))
    wait_for(lambda: any('开始了' in str(p[0]) and '▮▮▮' in str(p[2]) for p in s.panels))
    # Long presses may arrive as ordinary release/press pairs. Some clients
    # flag only the press, others mark both events or neither event.
    for flags in (0, 0, 1 << 31, 1 << 31, 0, 0):
        assert s.key(up=True)
        assert s.key(state=SUPER | flags)
        wait(.04)
    assert s.key(state=SUPER | (1 << 31), up=True)
    assert s.key(state=SUPER | (1 << 31))
    wait(.09)
    assert not s.commits and events() == ['started']
    s.key(0xffeb, SUPER, True)  # release Super before V
    assert s.key(118, 0, True)
    wait_for(lambda: s.commits == ['新句子'])
    wait_for(lambda: events() == ['started', 'stop', 'accept\t0'])
    assert any(any(str(text) == '新' and int(style) & 16 for text, style in panel[0])
               for panel in s.panels), 'Missing correction highlight'

    mode('correct')
    preview()
    assert s.key(0xff09, 0)  # Tab freezes auto commit
    assert s.key(0xff09, 0, True)
    wait(.6)
    assert len(s.commits) == 1
    assert '记住' in str(s.panels[-1][4]) and 'OpenVINO' in str(s.panels[-1][4])
    assert s.key(ord('1'), 0)
    wait_for(lambda: s.commits[-1] == '新候选' and events()[-1] == 'accept\t1')

    preview()
    assert s.key(0xff09, 0)
    wait_for(lambda: any('OpenVINO' in str(p[4]) for p in s.panels))
    s.ic.SelectCandidate(3)
    wait_for(lambda: s.commits[-1] == '新句子' and events()[-1] == 'learn\t1')

    preview()
    assert s.key(ord('0'), 0)
    wait_for(lambda: s.commits[-1] == '句子' and events()[-1] == 'original')
    preview()
    wait(.08)
    assert s.key(0xff0d, 0)
    wait_for(lambda: s.commits[-1] == '新句子' and events()[-1] == 'accept\t0')

    mode('confirm')
    def npu_preview():
        s.panels.clear()
        s.speak()
        wait_for(lambda: any('备选，请确认' in str(p[2]) and '备选文字' in str(p[0]) for p in s.panels))
        assert not s.panels[-1][4]

    count = len(s.commits)
    npu_preview()
    wait(.65)
    assert len(s.commits) == count
    assert s.key(0xff1b, 0)
    wait_for(lambda: events()[-1] == 'cancel')
    npu_preview()
    wait(.08)
    assert s.key(0xff0d, 0)
    wait_for(lambda: s.commits[-1] == '备选文字' and events()[-1] == 'accept\t0')
    assert len(s.commits) == count + 1
    count = len(s.commits)
    mode('correct')

    # Cancel with a pending debounced release. Its callback must not stop a
    # later utterance or send a second command to a retired worker.
    s.panels.clear()
    assert s.key()
    wait_for(lambda: any('开始了' in str(p[0]) for p in s.panels))
    assert s.key(up=True)
    assert s.key(0xff1b, 0)
    wait_for(lambda: events()[-1] == 'cancel')
    assert s.key()
    wait_for(lambda: events()[-1] == 'started')
    wait(.1)
    assert events()[-1] == 'started'
    assert s.key(0xff1b, 0)
    wait_for(lambda: events()[-1] == 'cancel')
    preview()
    s.ic.FocusOut()
    wait_for(lambda: events()[-1] == 'cancel')
    s.ic.FocusIn()
    preview()
    assert s.key(0xff1b, 0)
    wait_for(lambda: events()[-1] == 'cancel')
    for flag in [8, 1 << 36]:  # password, sensitive
        preview()
        s.ic.SetCapability(flag)
        wait_for(lambda: events()[-1] == 'cancel')
        previous = events()
        s.key()
        s.key(up=True)
        wait(.1)
        assert events() == previous
        s.ic.SetCapability(s.normal_flags)
    preview()
    s.ic.Reset()
    wait_for(lambda: events()[-1] == 'cancel')
    s.ic.SetCursorRect(14, 20, 1, 18)
    preview()
    s.ic.SetCursorRect(45, 30, 1, 18)
    wait_for(lambda: events()[-1] == 'cancel')
    preview()
    s.key(0xff51, 0)  # left arrow
    wait_for(lambda: events()[-1] == 'cancel')
    preview()
    s.key(ord('k'), 0)
    wait_for(lambda: events()[-1] == 'cancel')
    s.key(0xff1b, 0)

    # Lost key-up while changing focus must not swallow the next ordinary v.
    assert s.key()
    wait_for(lambda: events()[-1] == 'started')
    s.ic.FocusOut()
    wait_for(lambda: events()[-1] == 'cancel')
    s.ic.FocusIn()
    s.key(ord('v'), 0)
    assert s.key(0xff1b, 0)
    assert s.key(ord('n'), 0)
    previous = events()
    s.key()
    s.key(up=True)
    wait(.15)
    assert events() == previous, 'Voice interrupted an active composition'
    s.key(0xff1b, 0)

    for name in ('error', 'malformed', 'crash', 'hang'):
        mode(name)
        previous = events()
        if name == 'malformed':
            s.speak()
        else:
            s.tap()
        wait_for(lambda: events() != previous)
        wait(.1)
        s.key(0xff1b, 0)
    assert len(s.commits) == count
    mode('plain')
    s.speak()
    wait_for(lambda: s.commits[-1] == '中文')
    assert len(s.commits) == count + 1
    # A short tap continues capturing after release. The next activation
    # stops that recording without starting a new worker, even if held past
    # the automatic commit and repeated as synthetic key-up/key-down pairs.
    mode('wait-tap')
    count = len(s.commits)
    start = len(events())
    s.panels.clear()
    s.tap()
    wait_for(lambda: any('松开后说话' in str(p[0]) and '▮▮▮▮' in str(p[2]) and
                         'Enter' in str(p[3]) and '再按快捷键' in str(p[3]) and
                         'Esc' in str(p[3]) for p in s.panels))
    wait(.55)
    assert events()[start:] == ['started', 'tap'] and len(s.commits) == count
    assert s.key()
    wait_for(lambda: len(s.commits) == count + 1)
    assert any('CPU + NPU' in str(p[2]) for p in s.panels)
    for _ in range(3):
        assert s.key(up=True)
        assert s.key()
        wait(.04)
    assert s.key(up=True)
    wait(.15)
    assert events()[start:] == ['started', 'tap', 'stop', 'accept\t0']
    for action in ('focus', 'esc'):
        start = len(events())
        s.tap()
        wait_for(lambda: events()[start:] == ['started', 'tap'])
        if action == 'focus':
            s.ic.FocusOut()
        else:
            assert s.key(0xff1b, 0)
        wait_for(lambda: events()[start:] == ['started', 'tap', 'cancel'])
        if action == 'focus':
            s.ic.FocusIn()
    assert len(s.commits) == count + 1

    # These should be treated as holds even with no key repeat at all, or
    # when an early repeated press would otherwise look like a short tap.
    mode('plain')
    for repeated in (False, True):
        start = len(events())
        assert s.key()
        if repeated:
            assert s.key(state=SUPER | (1 << 31))
        else:
            wait(.44)
        assert s.key(up=True)
        wait_for(lambda: events()[start:] == ['started', 'stop', 'accept\t0'])

    # A pause beyond the previous silence endpoint must leave recording active.
    # Simulate a key held through automatic submission. Do not leak repeats
    # or the final release to the application, including keypad Enter.
    for sym in (0xff0d, 0xff8d):
        start = len(events())
        count = len(s.commits)
        s.tap()
        wait_for(lambda: events()[start:] == ['started', 'tap'])
        wait(1.7 if sym == 0xff0d else .25)
        assert len(s.commits) == count and events()[start:] == ['started', 'tap']
        assert s.key(sym, 0)
        wait_for(lambda: events()[start:] == ['started', 'tap', 'stop', 'accept\t0'])
        assert len(s.commits) == count + 1
        assert s.key(sym, 1 << 31)
        assert s.key(sym, 0, True)
        assert s.key(sym, 0) and s.key(sym, 0, True)
        assert len(s.commits) == count + 1
        wait(.09)
        assert not s.key(sym, 0), 'Voice intercepted an ordinary Enter after finishing'
        s.key(sym, 0, True)

    # Multi-segment text larger than a single read and the old 64 KiB limit
    # is held off the client until Enter, including a multibyte final edit.
    mode('long')
    start = len(events())
    count = len(s.commits)
    s.panels.clear()
    s.tap()
    wait_for(lambda: any('第一段语音' in str(p[0]) for p in s.panels))
    assert len(s.commits) == count
    s.enter()
    wait_for(lambda: any('已校正' in str(p[2]) for p in s.panels))
    assert s.key(0xff09, 0)
    wait(.6)
    assert events()[start:] == ['started', 'tap', 'stop']
    assert len(s.commits) == count
    assert any(any(str(text) == '新' and int(style) & 16 for text, style in p[0]) for p in s.panels)
    s.enter()
    wait_for(lambda: len(s.commits) == count + 1)
    assert s.commits[-1] == '这是一段长语音' * 6000 + '新字'
    wait_for(lambda: events()[start:] == ['started', 'tap', 'stop', 'accept\t0'])
    children = Path(f'/proc/{s.pid}/task/{s.pid}/children')
    wait_for(lambda: not children.read_text().strip())
    print('PASS  Isolated Fcitx manual stop, Esc, keypad Enter, long segments, hold, repeats, levels, confirmation, learning, privacy and cleanup')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--addon', type=Path, required=True, help='Built or installed localvoice.conf')
    with private_fcitx(parser.parse_args().addon) as session:
        check(session)
        check_startup(session)
