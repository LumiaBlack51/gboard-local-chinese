"""Edit learning and removal of utterance-specific corrections. No desktop access."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from worker import adaptive
from worker.correct import Lexicon
from worker.vocabulary import personal, update
from worker.review import review_text
from worker.text_policy import blocks


class ContextTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / adaptive.FILE
        d = self.root / 'cn_dicts'
        d.mkdir()
        (d / '8105.dict.yaml').write_text(
            '就\tjiu\t1\n感\tgan\t1\n改\tgai\t1\n进\tjin\t1\n桥\tqiao\t1\n星\txing\t1\n')
        (self.root / 'cloud-phrases.tsv').write_text('酒感\tjiugan\t10\n')
        self.raw = '请帮我把这个功能现在就感谢一下。'
        self.fixed = self.raw.replace('感谢','改进')

    def check(self, raw):
        return review_text(Lexicon(self.root), raw)

    def train(self, text, edited, count=2):
        for _ in range(count):
            adaptive.learn(self.root, text, edited)

    def test_no_sample_specific_behavior(self):
        for text in ('有没有值得改进的地方？如果有的话，那么你现在就感谢一下。',
                     '那那我就现在尝试一下，比如说 samantic analysis，比如说呃 parse tree，比如说 abstract Sentics tree.',
                     'Write a roos哎嗯English.', '哎嗯', 'roos', '我觉得应该感谢一下。'):
            r = self.check(text)
            self.assertEqual(r.default, text)
            for v,_ in r.alternatives:
                self.assertFalse(any(s in v for s in ('semantic analysis','syntax tree','rule','改进一下')))
                self.assertFalse(v.startswith('那我就'))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.check('用 open vino 测试 get hub。').default, '用 OpenVINO 测试 get hub。')

    def test_automatic_only_after_two_similar_corrections(self):
        self.train(self.raw,self.fixed,1)
        r = self.check(self.raw)
        self.assertEqual(r.default,self.raw)
        self.assertEqual(r.alternatives[0][0],self.fixed)
        for command in ['cancel','accept\t0','original']:
            r.feedback(self.root,command)
        self.assertEqual(self.check(self.raw).default,self.raw)
        similar = self.raw.replace('功能','模块')
        self.train(similar,similar.replace('感谢','改进'),1)
        for text in (self.raw,similar,self.raw.replace('这个功能','优化方案')):
            self.assertEqual(self.check(text).default,text.replace('感谢','改进'))
        for text in ('感谢一下。','你现在就感谢一下老师。','真心感谢一下。','感谢大家的支持。',
                     '请帮我把这个功能现在就感谢一下提建议的人。'):
            self.assertEqual(self.check(text).default,text)
        self.assertFalse(personal(self.root))
        self.assertEqual(list(adaptive.entries(self.root)),[('改进','gaijin','感谢',2)])
        self.assertNotIn('功能',self.path.read_text())
        self.assertNotIn('一下',self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)

    def test_accept_candidate_then_reject(self):
        self.train(self.raw,self.fixed,1)
        self.check(self.raw).feedback(self.root,'accept\t1')
        result = self.check(self.raw)
        self.assertEqual(result.default,self.fixed)
        self.assertFalse(personal(self.root))
        result.feedback(self.root,'original')
        self.assertEqual(self.check(self.raw).default,self.raw)
        self.assertFalse(any(t==self.fixed for t,_ in self.check(self.raw).alternatives))
        self.assertEqual(next(adaptive.entries(self.root))[-1],0)

    def test_retyping_original_suppresses_both_directions(self):
        self.train(self.raw,self.fixed)
        self.train(self.fixed,self.raw,1)
        self.assertEqual(self.check(self.raw).default,self.raw)
        self.assertEqual(self.check(self.fixed).default,self.fixed)
        self.assertEqual(list(adaptive.entries(self.root)),[('改进','gaijin','感谢',0)])

    def test_disjoint_senses_and_conflict(self):
        a,b = '用 greeny 做配色。','原来 greeny 是人名。'
        for raw,word in ((a,'GreenIO'),(b,'Grinny')):
            self.train(raw,raw.replace('greeny',word))
        self.assertIn('GreenIO',self.check(a).default)
        self.assertIn('Grinny',self.check(b).default)
        self.assertEqual(self.check('新版本 greeny 很快。').default,'新版本 greeny 很快。')
        self.train(a,a.replace('greeny','GreenLab'))
        self.assertEqual(self.check(a).default,a)
        self.assertEqual(len(self.check(a).alternatives),2)
        adaptive.forget(self.root,'GreenLab')
        self.assertIn('GreenIO',self.check(a).default)
        update(self.root,[('MyBrand','mybrand','greeny',3)])
        self.assertIn('MyBrand',self.check(a).default)
        adaptive.clear(self.root)
        self.assertFalse(self.path.exists())
        self.assertTrue(personal(self.root))

    def test_multiple_mixed_edits_and_word_boundaries(self):
        raw = '介绍 samantic analysis 和 abstract Sentics tree。'
        fixed = raw.replace('samantic','semantic').replace('Sentics','syntax')
        self.train(raw,fixed)
        self.assertEqual(self.check(raw).default,fixed)
        self.assertEqual(self.check('我认识 Sentics 先生。').default,'我认识 Sentics 先生。')
        for a,b in [('Write哎嗯English.', 'Write in English.'),
                    ('Draw a roos here.', 'Draw a rule here.'),
                    ('这个 sky kid 很好用。','这个 SkyKit 很好用。'),
                    ('我正在用 starlinka 终端。','我正在用 星桥SDK 终端。'),
                    ('这个 acount 很好。','这个 account 很好。')]:
            with self.subTest(a=a):
                self.train(a,b)
                self.assertEqual(self.check(a).default,b)
        self.assertEqual(self.check('Draw a roost here.').default,'Draw a roost here.')
        self.assertIn(('星桥SDK','xingqiaosdk','starlinka',2),list(adaptive.entries(self.root)))

    def test_dont_store_unrelated_edits(self):
        for a,b in [('这是语音。','这是语音。再写一句。'),('这是我说的内容。','这是内容。'),
                    ('重新写了。','整段删除。'),('我不去','我想去'),
                    ('Use 3.1mg now.','Use 5.1mg now.'),('My API_KEY.','My USER_KEY.'),
                    ('Visit https://example.org','Visit https://private.org'),
                    ('call me@hello.org','call them@hello.org'),('do not stop','do now stop'),
                    ('use \x60foo\x60 here','use \x60bar\x60 here'),('one','two'),
                    ('你好\nabc','你好\nxyz'),('测试 '+'a'*4096,'测试 abc')]:
            self.train(a,b)
            self.assertFalse(self.path.exists(), (a,b))

    def test_duplicate_occurrences_do_not_count_twice(self):
        self.train(self.raw*2,self.fixed*2,1)
        self.assertEqual(next(adaptive.entries(self.root))[-1],1)
        self.assertEqual(self.check(self.raw).default,self.raw)

    def test_concurrent_and_damaged_index(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda i: adaptive.learn(self.root,self.raw,self.fixed),range(2)))
        self.assertEqual(self.check(self.raw).default,self.fixed)
        self.path.write_bytes(b'bad')
        self.assertEqual(self.check(self.raw).default,self.raw)
        with self.assertRaises(ValueError):
            self.train(self.raw,self.fixed)
        self.assertEqual(self.path.read_bytes(),b'bad')

    def test_long_review(self):
        self.train(self.raw,self.fixed)
        body = '前面说的内容不要丢掉。' * 220
        text = body + self.raw
        self.assertEqual(''.join(blocks(text)),text)
        result = self.check(text)
        self.assertEqual(result.default,body+self.fixed)
        result.feedback(self.root,'original')
        self.assertEqual(self.check(self.raw).default,self.raw)
