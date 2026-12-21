"""Context scores over the text emitted by Zipformer's bilingual BPE pieces.

The mobile model publishes token spellings but no BPE ranks. Matching the
decoded pieces accepts all segmentations without enumerating token sequences.
Only acoustic hypotheses get scores. This module never rewrites output text.
"""
from itertools import product
import re

_MAX_TERMS = 512
_HAN = r'[\u3400-\u9fff]'
_TERM = re.compile(r'[a-zA-Z\u3400-\u9fff ]{2,64}')
_UNIT = re.compile(r'[a-zA-Z]+|' + _HAN)
_BOUNDARY = re.compile(r' |' + _HAN)
_LETTERS = re.compile(r' ?[A-Z]+')


def _variants(terms, alphabet):
    """Canonicalize English word starts to a space, including next to Han."""
    seen = set()
    for term in terms:
        if not isinstance(term, str) or not _TERM.fullmatch(term):
            continue
        units = _UNIT.findall(term)
        compact = ''.join(units).upper()
        if (len(compact) < 2 or not any(c.isascii() for c in compact)
                or not alphabet.issuperset(compact)):
            continue
        normal = ''.join(' ' + s.upper() if s.isascii() else s for s in units)
        if normal in seen:
            continue
        seen.add(normal)
        yield normal
        # A spoken initialism may appear as separate letters in one sentence
        # and as subword pieces without individual word starts in the next.
        spelled = ''.join(' ' + ' '.join(s) if s.isascii() and s.isupper() and 2 <= len(s) <= 6
                          else ' ' + s.upper() if s.isascii() else s for s in units)
        if spelled != normal:
            yield spelled
        # A short initialism can also arrive in letter groups. Limit this
        # expansion to a single unit, with at most eight spellings in total.
        if len(units) == 1 and compact == units[0] and 3 <= len(compact) <= 4:
            for gaps in product(('', ' '), repeat=len(compact) - 1):
                if len(set(gaps)) > 1:
                    yield ' ' + compact[0] + ''.join(g + c for g, c in zip(gaps, compact[1:]))
        if len(seen) == _MAX_TERMS:
            break


class BpeBias:
    """Track an uncommitted phrase prefix for each active decoder path."""

    def __init__(self, terms, symbols):
        self.pieces = {token: piece.replace('▁', ' ').upper() for token, piece in symbols.items()}
        self.letters = {i for i, piece in self.pieces.items()
                        if piece.isascii() and _LETTERS.fullmatch(piece)}
        alphabet = {c for i, piece in self.pieces.items()
                    if i in self.letters or not piece.isascii() for c in piece}
        self.terms = set(_variants(terms, alphabet))
        # prefix -> (current potential, verified shorter match, its end)
        self.scores = {'': (0., 0., 0)}
        for term in self.terms:
            letters = han = cut = 0
            vested = 0.
            for i, char in enumerate(term):
                if char == ' ' or not char.isascii():
                    if term[:i] in self.terms:
                        cut, vested = i, self.scores[term[:i]][0]
                if char != ' ':
                    if char.isascii():
                        letters += 1
                    else:
                        han += 1
                # A bare word start or Han prefix must not distort ordinary
                # Mandarin. Score by text length, independent of BPE splits.
                prefix = term[:i + 1]
                if prefix in self.terms:
                    # A short acronym may sound like an ordinary word. Keep
                    # its reward modest even when BPE adds spaces between letters.
                    if letters <= 4 and not han:
                        potential = .35 * letters
                    else:
                        potential = min(5., 1. + .55 * letters + .35 * han)
                elif letters >= 2:
                    potential = min(3.8, .42 * (letters - 1) + .25 * han)
                else:
                    potential = 0.
                self.scores[prefix] = (max(vested, potential), vested, cut)

        # Gate extra beam-search work by plausible acoustic starts. Include
        # English runs following a Han prefix as well as standalone phrases.
        starts = set()
        for term in self.terms:
            word = re.search('[A-Z]+', term)[0]
            starts.update(word[:n] for n in range(1, len(word) + 1))
        self.starts = [i for i, piece in self.pieces.items()
                       if piece == ' ' or (i in self.letters and piece.strip() in starts)]

    def advance(self, prefix, token, previous):
        """Extend, roll back or restart at a word boundary, in score deltas."""
        piece = self.pieces[token]
        if piece == ' ':  # freestanding SentencePiece word marker
            return prefix, 0.
        starts = token not in self.letters or piece.startswith(' ') or previous not in self.letters
        if token in self.letters and starts and not piece.startswith(' '):
            piece = ' ' + piece
        if not prefix and not starts:
            return '', 0.
        candidate = prefix + piece
        score, vested, cut = self.scores[prefix]
        if candidate in self.scores:
            return candidate, self.scores[candidate][0] - score
        if starts and prefix in self.terms:
            vested, cut = score, len(prefix)
        # A longer word invalidates a terminal prefix ("art" in "article").
        # Retain only a completed word or phrase before a real boundary.
        candidate = candidate[cut:]
        while candidate not in self.scores:
            boundary = _BOUNDARY.search(candidate, 1)
            candidate = candidate[boundary.start():] if boundary else ''
        return candidate, vested + self.scores[candidate][0] - score

    def unearned(self, prefix):
        """Incomplete matches can keep a path alive, never win a transcript."""
        score, vested, _ = self.scores[prefix]
        return 0. if prefix in self.terms else score - vested
