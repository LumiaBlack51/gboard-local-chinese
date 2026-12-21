import unittest
from qwen_session import FRAME, GAP, GUARD, split_pauses as segments, transcribe, windows, possible_echo

SPEECH = b'\x05\x00' * (FRAME // 2)
SILENCE = bytes(FRAME)
WHISPER = b'\xfc\xff' * (FRAME // 2)


class PauseTest(unittest.TestCase):
    def test_echo_is_only_a_flag(self):
        hints = 'east,blue sky,west,south,north'
        self.assertTrue(possible_echo('Then Blue sky, west, SOUTH north.', hints))
        self.assertFalse(possible_echo('blue sky west north south', hints))
        self.assertFalse(possible_echo('east blue sky west', hints))
        self.assertFalse(possible_echo('east blue sky west southern', hints))
        self.assertFalse(possible_echo('hello', ''))

    def test_no_model_for_silence(self):
        self.assertEqual(transcribe([SILENCE] * 6000, self.fail), [])

    def test_stop_is_explicit(self):
        calls = []
        def factory():
            calls.append('load')
            return lambda pcm: (len(pcm), None)
        chunks = [SPEECH, SILENCE * 500, WHISPER]
        size = FRAME * (1 + GUARD)
        self.assertEqual(transcribe(chunks, factory, splitter=segments), [size, size])
        self.assertEqual(calls, ['load'])

    def test_default_preserves_window_and_waits(self):
        data = (SPEECH * 100 + SILENCE * 200 + SILENCE * 600
                + WHISPER * 40 + SILENCE * 50)
        chunks = [data[:5], data[5:-1], data[-1:]]
        full = list(windows(chunks))
        self.assertEqual(b''.join(full), data)
        self.assertEqual(len(full), 4)
        seen = []
        def run(pcm):
            seen.append(pcm)
            return 'text', None
        self.assertEqual(transcribe(chunks, lambda: run), ['text', 'text'])
        self.assertEqual(seen, [full[0], full[3]])
        self.assertEqual(transcribe([SILENCE * 300 + b'\x04\x00'], lambda: run), ['text'])
        self.assertEqual(len(seen[-1]), FRAME)
        with self.assertRaises(ValueError):
            list(windows([b'z']))

    def test_boundaries(self):
        pcm = SPEECH + SILENCE * (GAP - 1) + WHISPER
        self.assertEqual(list(segments([pcm[:3], pcm[3:]])), [pcm])
        data = SPEECH * 300 + WHISPER * 2
        self.assertEqual(b''.join(segments([data])), data)
        data = SPEECH * 299 + SILENCE * 20 + WHISPER * 100
        self.assertEqual(b''.join(segments([data])), data)
        self.assertEqual(list(segments([WHISPER * 300, SILENCE * GAP])), [WHISPER * 300])
        with self.assertRaises(ValueError):
            list(segments([b'x']))

    def test_cancel_mid_pause(self):
        def check():
            raise InterruptedError
        with self.assertRaises(InterruptedError):
            transcribe([SILENCE] * 500, self.fail, check=check)

    def test_window_split_preserves_audio(self):
        from qwen_multi import pause_windows
        data = SPEECH * 200 + SILENCE * 40 + WHISPER * 300
        pieces = list(pause_windows([data[:123], data[123:]], 6))
        self.assertEqual(len(pieces[0]), 220 * FRAME)
        self.assertEqual(b''.join(pieces), data)
        self.assertTrue(all(len(p) <= 300 * FRAME for p in pieces))
        self.assertEqual(list(pause_windows([SPEECH * 301], 6)), [SPEECH * 300, SPEECH])

    def test_pause_never_drops_speech(self):
        for n in (0, 1, 48, 50, 100, 999):
            data = (SILENCE * n + SPEECH * 295 + SILENCE * n + WHISPER * 11) * 2
            pcm = list(segments([data]))
            self.assertTrue(all(FRAME <= len(p) <= 300 * FRAME for p in pcm))
            self.assertEqual(b''.join(pcm).replace(SILENCE, b''), data.replace(SILENCE, b''))


if __name__ == '__main__':
    unittest.main()
