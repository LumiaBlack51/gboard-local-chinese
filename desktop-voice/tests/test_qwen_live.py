"""No device or model required. Synthetic PCM and an isolated vocabulary."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext

from worker import qwen, recognize
from worker.correct import Lexicon
from worker.vocabulary import update


class LiveTests(unittest.TestCase):
    hints = ('rivers', 'blue sky', 'forests', 'meadows', 'clouds')
    echo = '听写blue sky, forests meadows clouds结束'
    speech = b'\x40\x00' * 320
    quiet = bytes(640)

    def test_shortened_then_unprompted(self):
        model = Mock(side_effect=[(self.echo, None), (self.echo, None), ('这是录音', None)])
        result = qwen.checked(model, self.speech, self.hints, [5, 6], None)
        self.assertEqual(result, qwen.Reading('这是录音', self.echo))
        self.assertEqual(model.call_args_list[1].kwargs, {'context': [5, 6]})
        self.assertEqual(model.call_args_list[2].kwargs, {'without_context': True})

    def test_real_list_or_disputed_number_needs_confirmation(self):
        model = Mock(return_value=(self.echo, None))
        self.assertTrue(qwen.checked(model, b'', self.hints, [], None).confirm)
        self.assertEqual(model.call_count, 3)
        model = Mock(side_effect=[(self.echo + ' 3', None), ('写 4', None)])
        self.assertTrue(qwen.checked(model, b'', self.hints, [], None).confirm)

    def test_ordinary_list_does_not_redecode(self):
        model = Mock(return_value=('blue sky forests meadows', None))
        self.assertFalse(qwen.checked(model, b'', self.hints, [], None).alternative)
        self.assertEqual(model.call_count, 1)

    def test_loading_overlaps_capture_and_silence_never_stops(self):
        control = recognize.Control()
        model = Mock(return_value=qwen.Reading('测试 UART。'))
        load = Mock(return_value=model)

        def packets():
            yield self.quiet * 3000
            load.assert_not_called()
            yield self.speech * 2
            load.assert_called_once()
            yield self.quiet * 3000
            self.assertFalse(control.stopped.is_set())
            yield self.speech * 10
            control.stop()
        result = qwen.transcript(packets(), load, control, self.fail)
        self.assertEqual(result.text, '测试 UART。 测试 UART。')
        load.assert_called_once()
        self.assertEqual(model.call_count, 2)

    def test_window_and_alternative_preserve_entire_utterance(self):
        pcm = self.speech * 200 + self.quiet * 30 + self.speech * 200
        pieces = list(qwen.windows([pcm[:123], pcm[123:]]))
        self.assertEqual(b''.join(pieces), pcm)
        self.assertEqual(len(pieces[0]), qwen.FRAME * 215)
        model = Mock(side_effect=[qwen.Reading('first'), qwen.Reading('second', 'other')])
        result = qwen.transcript([pcm], lambda: model, recognize.Control(), self.fail)
        self.assertEqual(result, qwen.Reading('first second.', 'first other.'))

    def test_low_noise_pause_preserves_pcm(self):
        data = self.speech * 230 + b'\x07\x00' * 6400 + self.speech * 200
        a, b = qwen.windows([data])
        self.assertTrue(230 * 640 <= len(a) <= 250 * 640)
        self.assertEqual(a+b, data)

    def test_failure_replays_once_and_preserves_previous_segments(self):
        model = Mock(side_effect=[qwen.Reading('kept'), RuntimeError()])
        load = Mock(return_value=model)
        fallback = Mock(return_value='replayed')
        control = recognize.Control()
        result = qwen.transcript([self.speech * 780], load, control, fallback)
        self.assertEqual(result.text, 'kept replayed replayed.')
        load.assert_called_once()
        self.assertEqual(fallback.call_count, 2)
        self.assertEqual(control.meter.npu, 'failed')

    def test_load_error_and_cancel(self):
        load = Mock(side_effect=OSError())
        result = qwen.transcript([self.speech], load, recognize.Control(), lambda _: 'ready')
        self.assertEqual(result.text, 'ready.')
        control = recognize.Control()

        def cancel():
            control.cancel()
            control.check()
        with self.assertRaises(recognize.Cancelled):
            qwen.transcript([self.speech], cancel, control, self.fail)

    def test_silent_worker_and_empty_frames(self):
        control = recognize.Control()
        control.meter.feed(self.quiet * 50)
        with patch.dict('os.environ', GBOARD_VOICE_BACKEND='qwen'), \
                patch.object(recognize, '_audio', return_value=nullcontext([self.quiet * 50])), \
                self.assertRaisesRegex(recognize.VoiceError, '静音'):
            recognize.run(control=control)

    def test_personal_words_not_in_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            update(root, [('SampleTerm', 'sampleterm', 'simple term', 2)])
            public, private = qwen.terms(Lexicon(root))
            self.assertIn('SampleTerm', private)
            self.assertNotIn('SampleTerm', public)
            self.assertNotIn('simple term', private)

    def test_join_uninterrupted_and_keep_final_stop(self):
        model = Mock(side_effect=[qwen.Reading('我们一直。', '他们一直。'),
                                 qwen.Reading('往前走。'), qwen.Reading('到公园。')])
        partials = []
        result = qwen.transcript([self.speech * 710], lambda: model, recognize.Control(),
                                 self.fail, partials.append)
        self.assertEqual(result.text, '我们一直往前走到公园。')
        self.assertEqual(result.alternative, '他们一直往前走到公园。')
        self.assertEqual(partials, ['我们一直', '我们一直往前走', '我们一直往前走到公园'])

    def test_pause_on_both_sides_with_background_noise(self):
        for frames, expected in [(8, '继续说下去。'), (20, '继续，说下去。'), (35, '继续。 说下去。')]:
            data = self.speech*230 + b'\x07\x00' * (320*frames) + self.speech*200
            model = Mock(side_effect=[qwen.Reading('继续。'), qwen.Reading('说下去。')])
            result = qwen.transcript([data], lambda: model, recognize.Control(), self.fail)
            self.assertEqual(result.text, expected)

    def test_punctuation_protection(self):
        for left in ('可以吗？', '注意！', '好的……', 'well...', 'U.S.', 'https://host.org.',
                     '3.14.', '继续，', '结束。”', 'yes!', 'no?', 'call a@b.net.'):
            self.assertEqual(qwen._boundary(left, '再试', 0), left + ' ')
        self.assertEqual(qwen._boundary('版本 3.', '14', 0), '版本 3. ')
        self.assertEqual(qwen._boundary('Keep going.', 'until', 70), 'Keep going ')
        self.assertEqual(qwen._boundary('Keep going.', 'until', 780), 'Keep going. ')

    def test_empty_segment_keeps_break(self):
        model = Mock(side_effect=[qwen.Reading('出发。'), qwen.Reading(''), qwen.Reading('回来。')])
        result = qwen.transcript([self.speech * 800], lambda: model, recognize.Control(), self.fail)
        self.assertEqual(result.text, '出发。 回来。')

    def test_term_join_requires_glossary_and_no_pause(self):
        lex = Mock()
        lex.technical.exact = {'sample phrase': ('sample phrase', 'phrase', False)}
        raw = '我们研究。Sample phrase。'
        for pcm, expected in [(self.speech * 100, '我们研究 Sample phrase。'),
                              (self.speech * 50 + self.quiet * 20 + self.speech * 50, raw)]:
            model = Mock(return_value=qwen.Reading(raw))
            got = qwen.transcript([pcm], lambda: model, recognize.Control(), self.fail,
                                  lexicon=lambda: lex)
            self.assertEqual(got.text, expected)
        for text in ('我们研究。Other topic。', '完成。Sample phrase comes next.',
                     '完成了？Sample phrase。', '好。Sample phrasebook。', '文件。Sample phrase.html'):
            self.assertEqual(qwen._term_join(text, lex.technical, 0), text)
