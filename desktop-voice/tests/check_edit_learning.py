#!/usr/bin/python3
"""Exercise post-commit edit learning on a private Fcitx bus with synthetic text.

Run /usr/bin/python3 -B tests/check_edit_learning.py --addon /path/to/localvoice.conf.
No real input surface, audio source, user dictionary or desktop bus is involved.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from check_addon import private_fcitx, wait, wait_for

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))

# Non-ASCII sentinels also catch byte vs. Unicode character offset mistakes.
LEFT, RIGHT = '🍃既有左侧文字｜', '｜右侧已有文字🌲'
FIRST = '请把英文词汇 sentiko 放到这里。'
SECOND = '麻烦把英文词汇 sentiko 放到这里。'
WRONG, RIGHT_WORD = 'sentiko', 'Sentica'
SURROUNDING, PASSWORD, SENSITIVE = 1 << 6, 1 << 3, 1 << 36
SETTLE = 1.55  # The addon's stable-edit timer is 1.2 seconds.

VOICE = r'''#!/usr/bin/python3 -B
import os
from pathlib import Path
import sys

text = (Path(os.environ['GBOARD_VOICE_HOME']) / 'utterance').read_text()
for line in sys.stdin:
    if line.strip() == 'stop':
        print('final', text, text, sep='\t', flush=True)
    elif line.strip() != 'tap':
        break
'''

# Record only synthetic data under the private test root. The real helper gets
# the exact same bytes as the probe and operates on an empty test dictionary.
LEARN = r'''#!/usr/bin/python3 -B
import json
import os
from pathlib import Path
import subprocess
import sys

home = Path(os.environ['GBOARD_VOICE_HOME'])
assert Path(os.environ['GBOARD_VOICE_RIME']) == home / 'rime'
with (home / 'calls').open('a') as f:
    print('start', file=f)
frame = sys.stdin.buffer.read()
with (home / 'frames').open('a') as f:
    print(json.dumps([sys.argv[1:], frame.decode('utf-8')]), file=f)
rc = subprocess.run([os.environ['TEST_VOICE_LEARN']], input=frame, timeout=4).returncode
with (home / 'exits').open('a') as f:
    print(rc, file=f)
sys.exit(rc)
'''


class Editor:
    """Model the client half of Fcitx's surrounding-text protocol."""

    def __init__(self, session):
        self.s = session
        self.ic = session.ic
        self.flags = session.normal_flags | SURROUNDING
        self.home = session.voice_home
        self.rime = self.home / 'rime'
        self.expected = []
        self.ic.SetCapability(self.flags)

    def field(self, body, cursor=None, anchor=None):
        """Notify Fcitx about the complete field. Arguments are offsets in the insertion."""
        cursor = len(body) if cursor is None else cursor
        anchor = cursor if anchor is None else anchor
        self.ic.SetSurroundingText(LEFT + body + RIGHT, len(LEFT) + cursor, len(LEFT) + anchor)

    def dictate(self, text=FIRST, *, echo=True):
        self.field('')
        (self.home / 'utterance').write_text(text)
        before = len(self.s.commits)
        self.s.speak()
        wait_for(lambda: len(self.s.commits) > before)
        assert self.s.commits[before:] == [text], 'Unexpected voice commit'
        if echo:
            # The editor acknowledges the exact insertion and its final caret.
            self.field(text)

    def replace(self, text, wrong=WRONG, right=RIGHT_WORD):
        start = text.index(wrong)
        self.field(text, start + len(wrong), start)
        self.field(text.replace(wrong, right), start + len(right))

    def retype(self, text):
        cursor = text.index(WRONG) + len(WRONG)
        self.field(text, cursor)
        for _ in WRONG:
            assert not self.s.key(0xff08, 0), 'Backspace was swallowed by the IME'
            self.s.key(0xff08, 0, True)
            text = text[:cursor-1] + text[cursor:]
            cursor -= 1
            self.field(text, cursor)
            wait(.035)
        for ch in RIGHT_WORD:
            shift = int(ch.isupper())
            assert not self.s.key(ord(ch), shift), 'Replacement key did not reach the editor'
            self.s.key(ord(ch), shift, True)
            text = text[:cursor] + ch + text[cursor:]
            cursor += 1
            self.field(text, cursor)
            wait(.035)
        # Backspacing and retyping form one correction, not a stream of examples.
        self.assert_frames()

    def assert_frames(self):
        assert (self.home / 'calls').read_text().splitlines() == ['start'] * len(self.expected), (
            'Unexpected or missing learner invocation')
        records = [json.loads(line) for line in (self.home / 'frames').read_text().splitlines()]
        assert records == [[[], frame] for frame in self.expected], (
            'Incorrect frame or surrounding content escaped the voice insertion')
        assert (self.home / 'exits').read_text().splitlines() == ['0'] * len(self.expected), (
            'voice-learn failed')

    def learned(self, original, wrong=WRONG, right=RIGHT_WORD):
        self.expected.append(original + '\t' + original.replace(wrong, right) + '\n')
        wait_for(lambda: len((self.home / 'exits').read_text().splitlines()) >= len(self.expected),
                 timeout=5)
        self.assert_frames()

    def unchanged(self, reason):
        wait(SETTLE)
        try:
            self.assert_frames()
        except AssertionError as exc:
            raise AssertionError(f'{reason} must not trigger learning') from exc


def check(s):
    from worker.correct import Lexicon
    from worker.review import review_text

    editor = Editor(s)
    snapshot = editor.rime / 'voice-local/edits.tsv'

    def default(text):
        return review_text(Lexicon(editor.rime), text).default

    assert default(FIRST) == FIRST
    editor.dictate()
    editor.unchanged('Plain commit')
    assert not snapshot.exists()
    editor.replace(FIRST)
    wait(.55)
    editor.assert_frames()  # Still settling.
    editor.learned(FIRST)
    assert snapshot.is_file(), 'Confirmed edit was not persisted'
    initial = review_text(Lexicon(editor.rime), FIRST)
    assert initial.default == FIRST, 'One edit was treated as conclusive'
    assert FIRST.replace(WRONG, RIGHT_WORD) in [value for value, _ in initial.alternatives]

    # Plain keyboard mode passes the direct keystrokes to this synthetic editor.
    s.controller.SetCurrentIM('keyboard-us')
    editor.dictate(SECOND)
    editor.retype(SECOND)
    editor.learned(SECOND)
    assert default(FIRST) == FIRST.replace(WRONG, RIGHT_WORD)
    unrelated = '收藏夹里有一张 sentiko 的相片。'
    assert default(unrelated) == unrelated, 'Local correction escaped its context'
    learned = snapshot.read_text()
    assert not any(part in learned for part in (LEFT, RIGHT, FIRST, SECOND))
    print('PASS  Selection replacement, per-key retyping, private frames and contextual correction')

    editor.dictate()
    editor.field(FIRST + '日程提醒')
    editor.unchanged('Trailing text added by the user')

    editor.dictate()
    outside = LEFT[:-1] + '改动' + FIRST[1:] + RIGHT
    s.ic.SetSurroundingText(outside, len(LEFT), len(LEFT))
    editor.unchanged('An edit across the left insertion boundary')

    editor.dictate()
    outside = LEFT + FIRST[:-1] + '改动' + RIGHT[1:]
    end = len(LEFT) + len(FIRST)
    s.ic.SetSurroundingText(outside, end, end)
    editor.unchanged('An edit across the right insertion boundary')

    editor.dictate(echo=False)
    editor.field(FIRST.replace(WRONG, RIGHT_WORD))
    editor.unchanged('Missing original echo')

    editor.dictate()
    editor.replace(FIRST)
    s.ic.FocusOut()
    editor.unchanged('Focus lost while waiting for the edit to settle')
    s.ic.FocusIn()

    for flag in (SENSITIVE, PASSWORD):
        editor.dictate()
        editor.replace(FIRST)
        s.ic.SetCapability(editor.flags | flag)
        editor.unchanged('Sensitive input after an edit')
        s.ic.SetCapability(editor.flags)

    s.ic.SetCapability(s.normal_flags)
    editor.dictate()
    editor.replace(FIRST)
    editor.unchanged('Surrounding-text capability unavailable')
    assert snapshot.read_text() == learned
    print('PASS  Ordinary commits, append, boundary, missing echo, lost focus and privacy guards')

    # The editor clears the document on Enter. The pending correction must be
    # handed off before that clear, without intercepting the application's key.
    s.ic.SetCapability(editor.flags)
    s.controller.SetCurrentIM('keyboard-us')
    source = '这个功能你现在就感谢一下。'
    for count in range(1, 3):
        editor.dictate(source)
        editor.replace(source, '感谢', '改进')
        assert not s.key(0xff0d, 0), 'Enter intercepted after ordinary editing'
        s.key(0xff0d, 0, True)
        s.ic.SetSurroundingText('', 0, 0)
        wait_for(lambda: len((editor.home / 'calls').read_text().splitlines())
                 == len(editor.expected) + 1, timeout=.95)
        editor.learned(source, '感谢', '改进')
        assert default(source) == (source if count == 1 else source.replace('感谢', '改进'))
    assert default('谢谢，真心感谢大家的帮助。') == '谢谢，真心感谢大家的帮助。'

    # The controller points at this temporary bus only. Exercise the actual
    # Fcitx option and confirm an otherwise eligible edit no longer starts a job.
    uri = 'fcitx://config/addon/localvoice'
    state = s.controller.GetConfig(uri)[0]
    state['LearnEdits'] = 'False'
    s.controller.SetConfig(uri, state)
    assert s.controller.GetConfig(uri)[0]['LearnEdits'] == 'False'
    learned = snapshot.read_bytes()
    editor.dictate()
    editor.replace(FIRST)
    editor.unchanged('LearnEdits disabled')
    assert snapshot.read_bytes() == learned
    children = Path(f'/proc/{s.pid}/task/{s.pid}/children')
    wait_for(lambda: not children.read_text().strip())
    print('PASS  Enter handoff, contextual Chinese edits, disabled learning and worker cleanup')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--addon', type=Path, required=True, help='Built localvoice.conf')
    conf = parser.parse_args().addon.resolve(strict=True)
    helper = (SOURCE / 'bin/voice-learn').resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='voice-edit-check-') as directory:
        home = Path(directory)
        (home / 'bin').mkdir()
        (home / 'rime').mkdir()
        for name, body in (('voice-worker', VOICE), ('voice-learn', LEARN)):
            program = home / 'bin' / name
            program.write_text(body)
            program.chmod(0o700)
        for name in ('calls', 'frames', 'exits'):
            (home / name).touch()
        env = {'GBOARD_VOICE_RIME': str(home / 'rime'), 'TEST_VOICE_LEARN': str(helper)}
        with patch.dict(os.environ, {**env, 'HOME': directory, 'XDG_RUNTIME_DIR': directory}), \
                private_fcitx(conf, home, env) as session:
            check(session)


if __name__ == '__main__':
    main()
