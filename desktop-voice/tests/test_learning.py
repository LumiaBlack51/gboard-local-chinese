from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from worker.correct import Lexicon
from worker.vocabulary import FILE, personal, update


class TestLearning(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = r = Path(d.name)
        (r / 'cn_dicts').mkdir()
        (r / 'cn_dicts/8105.dict.yaml').write_text(
            '星\txing\t1\n兴\txing\t2\n桥\tqiao\t5\n词\tci\t6\n库\tku\t2\n')
        (r / 'selection-learning').mkdir()

    def check(self, text):
        return Lexicon(self.root).review(text)

    def test_choices_and_feedback(self):
        r = self.check('用 open vino 测试 get hub。')
        self.assertEqual(r.default, '用 OpenVINO 测试 get hub。')
        self.assertEqual(r.alternatives[0][0], '用 OpenVINO 测试 GitHub。')
        for choice in ('cancel', 'learn\t9', 'accept\t0', 'accept\t2'):
            r.feedback(self.root, choice)
            self.assertFalse((self.root / FILE).exists())
        r.feedback(self.root, 'accept\t1')
        self.assertNotIn('测试', (self.root / FILE).read_text())
        self.assertEqual((self.root / FILE).stat().st_mode & 0o777, 0o600)
        corrected = self.check('请打开 get hub。')
        self.assertEqual(corrected.default, '请打开 GitHub。')
        corrected.feedback(self.root, 'original')
        self.assertEqual(self.check('打开 get hub').default, '打开 get hub')

    def test_english_and_mixed(self):
        self.check('我用 pytorch。').feedback(self.root, 'learn\t1')
        self.assertIn(('PyTorch', 'pytorch', 'pytorch'), personal(self.root))
        update(self.root, [('星桥SDK', 'xingqiaosdk', '星桥 s d k', 2)])
        self.assertEqual(self.check('接入星桥 s d k。').default, '接入星桥SDK。')
        self.assertIn('星桥SDK', Lexicon(self.root).hotwords())
        update(self.root, forget='星桥SDK')
        self.assertEqual(self.check('接入星桥 s d k。').default, '接入星桥 SDK。')

    def test_chinese_keyboard_feedback(self):
        (self.root / 'cloud-phrases.tsv').write_text('星桥词库\txingqiaociku\t900000\n')
        s = self.check('请更新兴桥词库。')
        self.assertEqual(s.raw, s.default)
        self.assertEqual(s.alternatives[0][0], '请更新星桥词库。')
        (self.root / 'selection-learning/xingqiaociku.tsv').write_text('星桥词库\txingqiaociku\t6\t1000\n')
        self.assertEqual(self.check('请更新兴桥词库。').default, '请更新星桥词库。')
        (self.root / 'voice-local').mkdir()
        (self.root / 'voice-local/keyboard.tsv').write_text('IceKit\ticekit\t1\t3000\n')
        self.assertEqual(self.check('ice kit').default, 'IceKit')

    def test_explicit_alias_wins_even_over_a_keyboard_entry(self):
        (self.root / 'cloud-phrases.tsv').write_text('星桥\txingqiao\t10\n')
        update(self.root, [('兴桥', 'xingqiao', '星桥', 3)])
        self.assertEqual(self.check('去星桥。').default, '去兴桥。')

    def test_no_full_sentence_learning(self):
        r = self.check('明天要给小王打电话。')
        r.add_alternative('明天要给小黄打电话。')
        r.feedback(self.root, 'accept\t1')
        self.assertFalse((self.root / FILE).exists())

    def test_teach_after_rejection_with_other_spacing(self):
        self.check('open vino').feedback(self.root, 'original')
        self.assertEqual(self.check('open vino').default, 'open vino')
        update(self.root, [('OpenVINO', 'openvino', 'openvino', 3)])
        self.assertEqual(self.check('open vino').default, 'OpenVINO')

    def test_preserve(self):
        for text in ('https://github.com/api', 'ID:NPU3', 'chatgpt-4', '129.98mg',
                     'www.github.com', 'example@github.com', 'npu_v2', 'do not call 123'):
            self.assertEqual(self.check(text).default, text)
        self.assertEqual(self.check('把 n p u 接入 p y t o r c h。').default, '把 NPU 接入 PyTorch。')

    def test_restore_failure(self):
        (self.root / FILE).write_text('damaged')
        self.assertEqual(self.check('hello').default, 'hello')
        with self.assertRaises(ValueError):
            update(self.root, [('Example', 'example', 'ex ample', 2)])
        self.assertEqual((self.root / FILE).read_text(), 'damaged')


if __name__ == '__main__':
    unittest.main()
