"""Conservative, reversible span edits. Never generate or store an utterance."""
from collections import defaultdict
from dataclasses import dataclass
import heapq
import re
from pathlib import Path
from string import ascii_letters as ASCII_LETTERS

from . import adaptive
from .spans import TOKEN, PROTECTED
from .vocabulary import (CODE, HAN, key, keyboard_rows, personal, readings, rows,
                         spelling, update, valid)

COMMON = frozenset('the this that with have from here there what when where will hello please just about some thanks today tomorrow your then good test like been they these which come know needs want would could should into'.split())


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    word: str
    code: str
    heard: str
    automatic: bool
    learned: bool = False


@dataclass
class Review:
    raw: str
    default: str
    alternatives: list  # [(sentence, Edit)]
    terms: list         # [(display spelling, keyboard code)]
    auto: list          # [Edit]

    def add_alternative(self, other):
        # A second model output is a whole sentence, never a learning sample.
        if (other and len(other) <= 2048 and other not in (self.raw, self.default)
                and all(other != v for v, _ in self.alternatives) and len(self.alternatives) < 5):
            self.alternatives.append((other, None))
            del self.terms[5 - len(self.alternatives):]

    def feedback(self, root, command):
        if command == 'original':
            learned = [e for e in self.auto if e.learned]
            if learned:
                adaptive.feedback(root, self.raw, learned, reject=True)
            changes = [(e.word, e.code, e.heard, -1) for e in self.auto
                       if not e.learned and valid(e.heard)]
        elif re.fullmatch(r'accept\t[1-5]', command) and int(command[-1]) <= len(self.alternatives):
            e = self.alternatives[int(command[-1]) - 1][1]
            if e is None:
                return
            if e.learned:
                adaptive.feedback(root, self.raw, [e])
                return
            changes = [(e.word, e.code, e.heard, 2)]
        elif re.fullmatch(r'learn\t[1-5]', command) and int(command[-1]) <= len(self.terms):
            word, code = self.terms[int(command[-1]) - 1]
            changes = [(word, code, word, 2)]
        else:
            return  # Plain acceptance, cancellation and unknown frames have no side effects.
        if changes:
            update(root, changes)


class Lexicon:
    def __init__(self, root, *, with_keyboard=True, technical=None):
        self.chars = readings(root)
        self.technical = technical
        self.exact, self.alias, self.phonetic = {}, defaultdict(dict), defaultdict(dict)
        self.blocked, self.known = set(), set()
        self.hot = {}
        self.learned = adaptive.Index(root)
        self.manual = set()
        for row in rows(Path(__file__).with_name('terms.tsv')):
            if len(row) >= 2:
                self.add(row[0], row[1], (1, 0, 0))
                for alias in row[2].split('|') if len(row) > 2 else ():
                    self.alias[key(alias)][row[0]] = ((1, 0, 0), row[1])
        try:
            local = personal(root)
        except (OSError, ValueError):
            local = {}
        for (word, code, heard), (score, stamp) in local.items():
            if score < 1:
                self.blocked.add((key(heard), word))
            else:
                rank = (3, score, stamp)
                self.known.add(word)
                self.add(word, code, rank)
                self.alias[key(heard)][word] = (rank, code)
                self.manual.add(key(heard))

        if with_keyboard:
            self.include_keyboard(root)

    def include_keyboard(self, root):
        for word, code, count, stamp in keyboard_rows(root):
            if valid(word) and CODE.fullmatch(code) and len(word) <= 24:
                self.add(word, code, (2, count, stamp))

    def add(self, word, code, rank):
        index = key(word)
        if index not in self.exact or self.exact[index][0] < rank:
            self.exact[index] = rank, word, code
        if re.fullmatch(HAN + '{2,10}', word):
            by_word = self.phonetic[code]
            by_word[word] = max(rank, by_word.get(word, rank))
        if rank[1] > 0:
            self.hot[word] = max(rank, self.hot.get(word, rank))

    def hotwords(self):
        local = heapq.nlargest(128, self.hot, key=self.hot.get)
        return local + self.technical.hotwords if self.technical else local

    def choices(self, text):
        norm = key(text)
        hit = self.exact.get(norm)
        aliases = sorted(self.alias.get(norm, {}).items(),
                         key=lambda item: item[1][0], reverse=True)
        # Explicitly taught mishearings take precedence even when the wrong word
        # happens to have its own valid keyboard entry.
        for word, (rank, code) in aliases:
            if rank[0] == 3 and (norm, word) not in self.blocked:
                yield word, code, True
                return
        if hit and (norm, hit[1]) not in self.blocked:
            yield hit[1], hit[2], True
            return
        chinese = re.fullmatch(HAN + '{2,10}', text)
        if not chinese or hit:
            for word, (rank, code) in aliases:
                if (norm, word) not in self.blocked:
                    yield word, code, False
            return
        paths = ['']
        for ch in text:
            paths = [p + s for p in paths for s in self.chars.get(ch, ())[:2]][:16]
        homophones = []
        for code in paths:
            for word, rank in self.phonetic.get(code, {}).items():
                if (len(word) == len(text) and (norm, word) not in self.blocked
                        and sum(a != b for a, b in zip(word, text)) == 1):
                    homophones.append((rank, word, code))
        for rank, word, code in sorted(homophones, reverse=True)[:3]:
            # Never silently resolve short names, ties, or imported weights.
            certain = len(homophones) == 1 and len(text) >= 4 and rank[1] >= 3
            yield word, code, certain
        for word, (rank, code) in aliases:
            if (norm, word) not in self.blocked:
                yield word, code, False

    def _phrases(self, text, tokens, protected):
        # Resolve a user's phrases before overlapping dictionary homophones.
        if not self.manual and not self.learned.initials:
            return {}
        found = {}
        initials = self.learned.initials | {w[0] for w in self.manual}
        for i, first in enumerate(tokens):
            if first.group()[0].lower() not in initials:
                continue
            for j in range(i, min(i + 12, len(tokens))):
                t = tokens[j]
                gap = text[tokens[j-1].end():t.start()] if j > i else ""
                if gap and (gap.strip() or not gap.isprintable()):
                    break
                if any(protected[t.start():t.end()]):
                    break
                span = text[first.start():t.end()]
                if len(span) > 32:
                    break
                if key(span) in self.manual:
                    found[i] = (j + 1, t.end(), span, list(self.choices(span)), False)
                    continue
                if i in found and not found[i][-1]:
                    continue
                options = [opt for opt in self.learned.match(span, text, first.start())
                           if (key(span), opt[0]) not in self.blocked]
                if options:
                    found[i] = (j + 1, t.end(), span, options, True)
        return found

    def review(self, text):
        protected = [False] * len(text)
        for match in PROTECTED.finditer(text):
            protected[match.start():match.end()] = [True] * len(match.group())
        tokens = list(TOKEN.finditer(text))
        phrases = self._phrases(text, tokens, protected)
        auto, proposals, terms = [], [], {}
        i = 0
        while i < len(tokens):
            start = tokens[i].start()
            if protected[start]:
                i += 1
                continue
            best = phrases.get(i)
            for j in range(i, min(i + 12, len(tokens))):
                if j in phrases:
                    break
                t = tokens[j]
                if j > i:
                    gap = text[tokens[j - 1].end():t.start()]
                    if gap and (gap.strip() or any(c in gap for c in '\r\n\u2028\u2029')):
                        break
                if any(protected[t.start():t.end()]):
                    break
                end = t.end()
                span = text[start:end]
                if len(span) > 32:
                    break
                if len(span) < 2:
                    continue
                opts = list(self.choices(span))
                if opts:
                    best = (j + 1, end, span, opts, False)
            if not best:
                piece = tokens[i].group()
                if (len(piece) >= 3 and piece.isascii() and piece.isalpha()
                        and piece.lower() not in COMMON and valid(piece)):
                    terms.setdefault(piece, piece.lower())
                i += 1
                continue
            i, end, span, opts, learned = best
            if not opts:
                continue
            heard = ' '.join(span.split())
            target, code, sure = opts[0]
            if sure or target == heard:
                if not learned and target not in self.known:
                    terms.setdefault(target, code)
                if target != span:
                    auto.append(Edit(start, end, target, code, heard, True, learned))
            elif learned or valid(heard):
                for word, code, _ in opts:
                    if word != heard:
                        proposals.append(Edit(start, end, word, code, heard, False, learned))

        grouped = []
        if self.technical:
            reserved = [(e.start, e.end) for e in auto + proposals if e.learned or e.automatic]
            suggestions = []
            for hit in self.technical.hits(text, self.chars):
                start, end = hit.start, hit.end
                heard = text[start:end]
                if (key(heard) in self.manual or (key(heard), hit.word) in self.blocked
                        or self.learned.declined(heard, hit.word, text, start)
                        or any(start < b and end > a for a, b in reserved)):
                    continue
                # A certain spelling normalization can be declined with 0.
                # Phonetic suggestions only count as contextual feedback.
                edit = Edit(start, end, hit.word, hit.code, heard, hit.sure, not hit.sure)
                if hit.sure:
                    reserved.append((start, end))
                    auto.append(edit)
                    proposals = [p for p in proposals if p.end <= start or p.start >= end]
                elif not any(p.start < end and start < p.end and p.word == hit.word
                             for p in suggestions):
                    suggestions.append(edit)
                    if (hit.word.lower() in text.lower() and ' ' in hit.word
                            and not any(p.start < end and start < p.end for p in grouped)):
                        grouped.append(edit)
            proposals = [e for e in proposals if e.learned] + suggestions[:4] + [
                e for e in proposals if not e.learned]

        def apply(edits):
            result = text
            for e in sorted(edits, key=lambda e: e.start, reverse=True):
                word = e.word
                if e.learned:
                    if e.start and word[0] in ASCII_LETTERS and result[e.start-1] in ASCII_LETTERS:
                        word = ' ' + word
                    if e.end < len(result) and word[-1] in ASCII_LETTERS and result[e.end] in ASCII_LETTERS:
                        word += ' '
                result = result[:e.start] + word + result[e.end:]
            return result

        default = apply(auto)
        alternatives, seen = [], {text, default}
        if len(grouped) >= 2:
            # Repeated references corroborated by an exact mention: offer one
            # optional whole-sentence version. No mass teaching from one click.
            together = apply(auto + grouped)
            if together not in seen:
                alternatives.append((together, None))
                seen.add(together)
        for e in sorted(proposals, key=lambda e: not e.learned):
            candidate = apply(auto + [e])
            if candidate not in seen:
                alternatives.append((candidate, e))
                seen.add(candidate)
            if len(alternatives) >= 5:
                break
        # Offer one short, standalone Chinese term on explicit selection only.
        standalone = text.rstrip('。！？.!?')
        if re.fullmatch(HAN + '{2,6}', standalone) and not auto and not alternatives:
            code = spelling(standalone, self.chars)
            if CODE.fullmatch(code) and standalone not in self.known:
                terms.setdefault(standalone, code)
        return Review(text, default, alternatives,
                      list(terms.items())[:min(3, 5 - len(alternatives))], auto)
