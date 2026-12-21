"""Synthetic, isolated dictionaries. No network, user input or live model."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import importlib.util
import os
import unittest

from worker import adaptive, lex_cache, technical
from worker.correct import Lexicon
from worker.review import review_text
from worker.vocabulary import personal, update


@unittest.skipUnless(importlib.util.find_spec('rapidfuzz'), 'Use the voice venv with the terminology extension')
class Terminology(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root/'index.json'
        self.terms = self.root/'source.tsv'
        self.terms.write_text('I2S\tacronym\t98\nI2C\tacronym\t99\nSPI\tacronym\t80\n'
                              'LLDB\tacronym\t67\nGPIO\tacronym\t77\nIT\tacronym\t45\n'
                              'semantic analyzer\tphrase\t84\nsyntax tree\tphrase\t50\n'
                              'lexical analysis\tphrase\t55\nbinary search\tphrase\t67\n')
        english = self.root/'dictionary'
        english.write_text('it IH T\n')
        self.enterContext(patch.dict(os.environ, {'GBOARD_VOICE_TECH_INDEX':str(self.path),
                                               'XDG_RUNTIME_DIR':directory.name}))
        try:
            technical.build(self.terms,self.path,{'方':('fang',)},english)
        except OSError:
            self.skipTest('Install eSpeak NG')
        self.index = technical.open_index()

    def check(self, text):
        return review_text(Lexicon(self.root,technical=self.index),text)

    def test_hint_source_and_cache(self):
        for _ in range(2):
            published = []
            lex_cache.prepare(self.root, published.append, self.index)
            for lex in published:
                self.assertIn('semantic analyzer',lex.hotwords())
                self.assertIn('i 方 s',lex.hotwords())
                self.assertIn('i two c',lex.hotwords())
                self.assertNotIn('IT',lex.hotwords())
        self.assertNotIn('semantic analyzer',lex_cache._cache_file().read_text())
        self.assertNotIn('semantic analyzer',Lexicon(self.root).hotwords())

    def test_regular_initialisms(self):
        for old, new in (('i 方 s','I2S'),('i二c','I2C'),('I squared S','I2S'),
                         ('i two c','I2C'),('iSquared C','I2C'),('iSquared S','I2S'),('s p i','SPI'),('spi','SPI'),
                         ('gp I o','GPIO'),('l ldb','LLDB')):
            with self.subTest(heard=old):
                self.assertEqual(self.check('请使用 '+old+' 接口。').default,'请使用 '+new+' 接口。')
        self.assertFalse(personal(self.root))

    def test_normalization_reversible(self):
        raw = '请使用 i two s 总线。'
        result = self.check(raw)
        self.assertIn('I2S',result.default)
        result.feedback(self.root,'original')
        self.assertEqual(self.check(raw).default,raw)

    def test_only_propose_phonetic_matches(self):
        for raw,fixed in (('Use lexico analysis.', 'Use lexical analysis.'),
                          ('创建 cmantic and lesser。','创建 semantic analyzer。'),
                          ('说的是 I phone c。','说的是 I2C。'),
                          ('Build a samantic analyzer.', 'Build a semantic analyzer.')):
            with self.subTest(raw=raw):
                r = self.check(raw)
                self.assertEqual(r.default,raw)
                self.assertIn(fixed,[a for a,e in r.alternatives])
        self.assertFalse(list(adaptive.entries(self.root)))

    def test_repeated_terms_optional_group_does_not_mass_teach(self):
        text = '先说 semantic analyzer，再说 samantic analyzer，还有 cementalizer。'
        result = self.check(text)
        self.assertEqual(result.default,text)
        self.assertEqual(result.alternatives[0][0].count('semantic analyzer'),3)
        result.feedback(self.root,'accept\t1')
        self.assertFalse(list(adaptive.entries(self.root)))

    def test_user_learning_precedes_glossary(self):
        raw = '这个接口叫 I phone c。'
        for _ in range(2):
            r = self.check(raw)
            self.assertEqual(r.default,raw)
            idx = next(i for i,(alt,e) in enumerate(r.alternatives,1) if 'I2C' in alt)
            r.feedback(self.root,'accept\t'+str(idx))
        r = self.check(raw)
        self.assertIn('I2C',r.default)
        self.assertEqual(next(adaptive.entries(self.root))[1],'itwoc')
        self.assertEqual(self.check('I phone c 是别的东西。').default,'I phone c 是别的东西。')
        r.feedback(self.root,'original')
        after = self.check(raw)
        self.assertEqual(after.default,raw)
        self.assertFalse(any('I2C' in v for v,_ in after.alternatives))
        update(self.root,[('PicoX','picox','spi',3)])
        self.assertEqual(self.check('模块 spi。').default,'模块 PicoX。')

    def test_do_not_corrupt_ordinary_text(self):
        for text in ('Do it again.', 'A spy was watching.', 'I see a bird.', 'I want to see it.',
                     'They use spi_flag.', 'spi() is code', 'name@spi.com', 'https://example.org/spi',
                     'Do not touch 3.1mg', 'A pie is nice.', 'The I2C device', 'I like my phone.'):
            with self.subTest(text=text):
                self.assertEqual(self.check(text).default,text)
        with patch('worker.technical.ipa', side_effect=OSError):
            self.assertEqual(self.check('Use an unfamiliar phrase.').default,'Use an unfamiliar phrase.')

    def test_damage_or_disable(self):
        with patch.dict(os.environ,{'GBOARD_VOICE_TECH_INDEX':'off'}):
            self.assertIsNone(technical.open_index())
        self.path.write_text('not JSON')
        self.assertIsNone(technical.open_index())
