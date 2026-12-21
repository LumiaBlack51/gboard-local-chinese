"""Synthetic BPE and decoder checks. No access to user dictionaries or audio."""
from itertools import product
from string import ascii_uppercase
from types import SimpleNamespace
import unittest

import numpy as np

from .bpe_bias import BpeBias
from .stream import _Bias, _Path, _Recognizer


PIECES = ('<blk>', '<sos/eos>', '<unk>', '▁', '▁AL', 'PHA', '▁ALPHA', '▁TEST',
          '▁B', 'ETA', '▁BET', '▁AX', '▁PH', '▁NETWORK', '▁NET', 'WORK', '▁CAT',
          '新', '型', '值', '和', *ascii_uppercase)
SYMBOLS = dict(enumerate(PIECES))
ID = {s: i for i, s in SYMBOLS.items()}


def score(words, *pieces):
    """Return search potential and the amount actually earned at a segment end."""
    graph = BpeBias(words, SYMBOLS)
    prefix, total, previous = '', 0., 0
    for piece in pieces:
        prefix, bonus = graph.advance(prefix, ID[piece], previous)
        total += bonus
        previous = ID[piece]
    return total, total - graph.unearned(prefix)


class BpeTests(unittest.TestCase):
    def test_variable_bpe_partitions_and_word_markers(self):
        terms = ['alpha test']
        full = score(terms, '▁ALPHA', '▁TEST')
        self.assertGreater(full[1], 0.)
        for path in [('▁AL', 'PHA', '▁TEST'),
                     ('▁', 'A', 'L', 'PHA', '▁', 'T', 'E', 'S', 'T'),
                     ('A', 'L', 'P', 'H', 'A', '▁TEST')]:
            self.assertEqual(score(terms, *path), full)
        self.assertEqual(score(terms, '▁ALPHA', 'T', 'E', 'S', 'T'), (0., 0.))

    def test_boundaries_and_incomplete_prefix_refund(self):
        terms = ['net', 'network test']
        partial, earned = score(terms, '▁NET', 'WORK')
        self.assertGreater(partial, 0.)
        self.assertEqual(earned, 0.)
        self.assertEqual(score(terms, '▁NETWORK', '▁CAT'), (0., 0.))
        self.assertEqual(score(['net'], '▁NET', 'WORK'), (0., 0.))
        self.assertEqual(score(['net'], '▁CAT', 'N', 'E', 'T'), (0., 0.))
        self.assertGreater(score(['net'], '▁NET', '和')[1], 0.)

    def test_shorter_phrase_is_kept_when_longer_match_fails(self):
        terms = ['alpha', 'alpha network test']
        first = score(terms, '▁ALPHA')[1]
        self.assertGreater(first, 0.)
        self.assertAlmostEqual(score(terms, '▁ALPHA', '▁NETWORK')[1], first)
        self.assertAlmostEqual(score(terms, '▁ALPHA', '▁NETWORK', '▁CAT')[1], first)
        self.assertAlmostEqual(score(terms, '▁ALPHA', '▁ALPHA')[1], 2 * first)

    def test_mixed_and_spelled_initialism(self):
        terms = ['新型 alpha 值']
        self.assertEqual(score(terms, '新', '型'), (0., 0.))
        self.assertEqual(score(terms, '新', '型', '和'), (0., 0.))
        matched = score(terms, '新', '型', '▁AL', 'PHA', '值')
        self.assertGreater(matched[1], 0.)
        self.assertEqual(score(terms, '新', '型', 'A', 'L', 'PHA', '值'), matched)
        whole = score(['AXP'], '▁AX', 'P')
        self.assertGreater(whole[1], 0.)
        self.assertEqual(score(['AXP'], '▁AX', '▁', 'P'), whole)
        self.assertEqual(score(['AXP'], '▁', 'A', '▁', 'X', '▁', 'P'), whole)

    def test_independent_limits_and_unknown_symbols(self):
        han = [''.join(s) for s in product('新型值和', repeat=4)]
        latin = [''.join(s).lower() for s in product(ascii_uppercase, repeat=2)]
        invalid = [None, 'A1', '☃', 'A\tB', 'A' * 65, '未知alpha']
        bias = _Bias(iter(invalid + han + latin), SYMBOLS)
        self.assertEqual(bias.words, {tuple(map(ID.get, term)) for term in han[:64]})
        self.assertEqual(bias.bpe.terms, {' ' + term.upper() for term in latin[:512]})
        self.assertIsNone(_Bias(invalid + han, SYMBOLS).bpe)
        self.assertIn(' ALPHA TEST', _Bias('新型/Alpha Test', SYMBOLS).bpe.terms)

    def test_acoustic_shortlist_before_pruning(self):
        engine = _Recognizer.__new__(_Recognizer)
        engine.bias = _Bias(['network'], SYMBOLS)
        logits = np.full((1, len(SYMBOLS)), -30., dtype=np.float32)
        for i, piece in enumerate(['新', '型', '值', '和', '▁NETWORK']):
            logits[0, ID[piece]] = -i * .25
        paths = engine._beam([_Path()], logits.copy())
        self.assertLessEqual(len(paths), 4)
        self.assertEqual(paths[0].ids[-1], ID['▁NETWORK'])
        logits[0, ID['▁NETWORK']] = -100.
        paths = engine._beam([_Path()], logits)
        self.assertFalse(any(p.ids[-1] == ID['▁NETWORK'] for p in paths))

    def test_greedy_han_until_plausible_latin_onset(self):
        engine = _Recognizer.__new__(_Recognizer)
        engine.bias = _Bias(['new', '新alpha'], SYMBOLS)
        engine.starts = np.asarray(engine.bias.bpe.starts)
        logits = np.full((1, len(SYMBOLS)), -30., dtype=np.float32)
        engine.decoder = SimpleNamespace(run=lambda *_: [None])
        engine.joiner = SimpleNamespace(run=lambda *_: [logits.copy()])
        stream = SimpleNamespace(contexts=None, paths=[_Path()], beam=False)
        frame = np.zeros(512, dtype=np.float32)
        logits[0, ID['新']] = 0.
        engine._step(stream, frame)
        self.assertFalse(stream.beam)
        self.assertEqual(stream.paths[0].bpe, '新')
        logits[0, ID['▁ALPHA']] = -.5
        engine._step(stream, frame)
        self.assertTrue(stream.beam)
        self.assertEqual(stream.paths[0].ids[-2:], (ID['新'], ID['▁ALPHA']))


if __name__ == '__main__':
    unittest.main()
