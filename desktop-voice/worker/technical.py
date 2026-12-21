"""Optional offline glossary. Spelling and acoustic hints come from standard terms,
never from a table of recognizer failures. Weak phonetic hits require selection.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tempfile

from .phonetics import ipa, loose
from .vocabulary import key, rows, valid
from .spans import PROTECTED

VERSION = 2
DIGITS = 'zero one two three four five six seven eight nine'.split()
HAN_DIGITS = '零一二三四五六七八九'
# Alternative readings of a superscript in a letter-number-letter initialism.
POWERS = {'2': ('squared', '平方', '方'), '3': ('cubed', '立方')}
TERM = re.compile(r'[a-zA-Z][a-zA-Z0-9]*(?: [a-zA-Z]+){0,4}')
NUMBERED = re.compile(r'([A-Z]{1,4})([0-9])([A-Z]{1,4})')
LATIN = re.compile('[a-zA-Z]+')
PIECE = re.compile(r'[a-zA-Z]+|[0-9]+|[\u3400-\u9fff]')
SPECIAL = re.compile(r'[\w.+-]+@[\w.-]+|(?:https?://|www\.)\S+|[^\s]*[/_@=\\#][^\s]*|'
                     r'[\w]+(?:[.-]\w+)+|[a-zA-Z]+\(|\x60[^\x60]*\x60')
DEFAULT = Path(os.environ.get('GBOARD_VOICE_HOME') or '~/.local/share/gboard-local-voice').expanduser()


def _readings(term, kind):
    if kind != 'acronym':
        yield term.lower()
    elif m := NUMBERED.fullmatch(term):
        first, n, last = m.groups()
        for number in (DIGITS[int(n)], HAN_DIGITS[int(n)], *POWERS.get(n, ())):
            yield ' '.join([*first, number, *last]).lower()
    elif term.isalpha() and term.isascii() and term.isupper():
        yield ' '.join(term).lower()


def _spelling(term):
    return ''.join(DIGITS[int(c)] if c.isdigit() else c for c in term.lower() if c.isalnum())


def _convert_han(text, chars):
    parts = []
    for t in text.split():
        if t.isascii():
            parts.append(t)
        elif all(ch in chars for ch in t):
            parts.extend(chars[ch][0] for ch in t)
        else:
            return ''
    return ' '.join(parts)


def build(source, dest, chars, english=Path('/usr/share/pocketsphinx/model/en-us/cmudict-en-us.dict')):
    """One-time preparation. Store no user sentences and no raw dictionary dump."""
    from rapidfuzz import fuzz  # fail before publishing an unusable index
    known = set()
    if english.is_file():
        with english.open(encoding='utf8', errors='ignore') as f:
            known = {line.partition(' ')[0].lower() for line in f}
    items = {}
    for fields in rows(source, limit=4 << 20):
        if len(fields) < 3:
            continue
        term, kind, weight = fields[:3]
        if (not valid(term) or len(term) > 32 or not TERM.fullmatch(term)
                or kind not in ('phrase','name','acronym') or not weight.isdigit()):
            continue
        if kind == 'acronym':
            term = term.upper()
        item = (int(weight), term, kind)
        norm = term.lower()
        if norm not in items or item > items[norm]:
            items[norm] = item

    entries, hot, common_parts = [], {}, set()
    for weight, term, kind in sorted(items.values(), reverse=True)[:6000]:
        # A dictionary word that also denotes an initialism is ambiguous.
        common = not known or term.lower() in known
        if kind != 'acronym' and (len(term) < 5 or ' ' not in term and common):
            continue
        if kind == 'acronym' and not 2 <= len(term) <= 8:
            continue
        if kind == 'acronym':
            name = term.lower()
            for i in range(len(name)):
                for end in range(i+2, len(name)+1):
                    if not known or name[i:end] in known:
                        common_parts.add(name[i:end])
        forms = []
        for spoken in _readings(term, kind):
            latin = _convert_han(spoken, chars)
            phone = ipa(latin) if latin else ''
            forms.append([spoken, phone])
            if NUMBERED.fullmatch(term):
                hot[spoken] = None
        if not forms:
            continue
        if term.replace(' ', '').isalpha() and not common:
            if kind != 'acronym' or 3 <= len(term) <= 6:
                hot[term] = None
        entries.append([term, kind, common, forms])
    if not entries:
        raise ValueError('Empty glossary')
    # Reserve space for personal terms passed first by the worker.
    data = dict(version=VERSION, hot=list(hot)[:440], entries=entries, common=sorted(common_parts))
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
        try:
            f.write(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode())
            f.close()
            os.replace(f.name, dest)
        finally:
            Path(f.name).unlink(missing_ok=True)
    return len(entries), len(data['hot'])


@dataclass(frozen=True)
class Hit:
    start: int
    end: int
    word: str
    score: float
    sure: bool

    @property
    def code(self):
        return _spelling(self.word)


class TechnicalIndex:
    def __init__(self, data):
        from rapidfuzz import fuzz, process
        self.ratio = fuzz.ratio
        self.extract = process.extract
        self.hotwords = data['hot']
        self.common = set(data['common'])
        self.exact, self.short = {}, {}
        self.phones, self.targets = [], []
        for term, kind, common, forms in data['entries']:
            self.exact[term.lower()] = (term, kind, common)
            for spoken, phone in forms:
                if kind == 'acronym':
                    self.short[spoken] = (term, common)
                if phone and (kind == 'phrase' or NUMBERED.fullmatch(term)
                              or kind == 'name' and len(term) >= 7):
                    self.phones.append(loose(phone))
                    self.targets.append((term, kind, phone))

        self.compact = {key(k):v for k,v in self.short.items() if NUMBERED.fullmatch(v[0])}

    def _sounds(self, roman, has_han, mentioned):
        if not 5 <= len(roman) <= 48:
            return
        try:
            phone = ipa(roman)
        except (OSError, AttributeError, UnicodeError):
            return
        approx = loose(phone)
        if not approx:
            return
        letters = key(roman)
        for _, score, i in self.extract(approx, self.phones, scorer=self.ratio,
                                        limit=6, score_cutoff=70):
            term, kind, native = self.targets[i]
            if kind == 'acronym':
                # Only suggest numbered forms when the surrounding letters
                # agree. Never guess digits from a word on its own.
                m = NUMBERED.fullmatch(term)
                if (len(roman.split()) >= 3 and score >= 92
                        and ((letters.startswith(m[1].lower()) and letters.endswith(m[3].lower()))
                             or len(native) >= 8 and self.ratio(phone,native) >= 92)):
                    yield term, score * .85
                continue
            if not (letters[0] == term[0].lower() or approx[:1] == self.phones[i][:1]):
                continue
            # A spelling score helps with OOV names. Phonetic agreement covers
            # contractions, deletions and boundaries placed inside a word.
            sounds = self.ratio(phone, native)
            spelling = self.ratio(letters, key(term))
            total = .47*score + .30*sounds + .23*spelling
            if kind == 'phrase':
                # Other exact mentions in this dictation give extra evidence
                # without training on the utterance or mutating any dictionary.
                repeated = term.lower() in mentioned
                if repeated and score >= 79 and sounds >= 48 and len(letters) >= 9:
                    yield term, min(98, total+9)
                elif (sounds >= 60 and total >= (79 if has_han else 72)
                      and (min(len(letters),len(key(term))) >= 9 or total >= 84)):
                    yield term,total
            elif not has_han and total >= 90 and spelling >= 80:
                yield term, total

    def hits(self, text, chars):
        """Bound the work on long utterances. Return possible span edits."""
        if not LATIN.search(text):
            return []
        guard = [False]*len(text)
        for m in SPECIAL.finditer(text):
            guard[m.start():m.end()] = [True]*len(m.group())
        tokens = list(PIECE.finditer(text))
        regions, protected, hits, mentioned = [], [], {}, set()
        # First reserve exact dictionary words so guesses cannot corrupt them.
        for i, first in enumerate(tokens):
            if not LATIN.fullmatch(first[0]) or guard[first.start()]:
                continue
            start = first.start()
            latin = True
            for j in range(i, min(i+6,len(tokens))):
                t = tokens[j]
                if j > i and text[tokens[j-1].end():t.start()].strip():
                    break
                if guard[t.start()] or t.end()-start > 48:
                    break
                latin = latin and bool(LATIN.fullmatch(t[0]))
                if not latin and len(first[0]) > 4:
                    break
                heard = text[start:t.end()]
                norm = ' '.join(heard.lower().split())
                exact = self.exact.get(norm)
                short = self.short.get(norm)
                if latin and not short and j > i and len(norm) <= 12:
                    # Initials may be segmented inconsistently by a BPE model.
                    # Don't merge ordinary words into an abbreviation.
                    merged = self.exact.get(key(norm))
                    if (merged and merged[1] == 'acronym' and not merged[2]
                            and 4 <= len(merged[0]) <= 7 and
                            any(len(w) > 1 and w not in self.common for w in norm.split())
                            and max(map(len,norm.split())) <= 3):
                        short = merged[0], False
                if latin and not short and j > i and len(norm) <= 16:
                    # An ASR token may join an initial to a spoken number.
                    # Only full, known letter-number-letter readings qualify.
                    short = self.compact.get(key(norm))
                if not latin and not short:
                    compact = key(norm)
                    # Spaces at script boundaries may be absent in ASR.
                    short = self.compact.get(compact) if len(compact) <= 12 else None
                if exact or short:
                    term, kind, common = exact or (short[0], 'acronym', short[1])
                    if exact and kind == 'phrase':
                        mentioned.add(norm)
                    if kind == 'acronym' and heard != term:
                        sure = (not common and len(term) >= 3 and
                                (heard.islower() or heard.isupper() or ' ' in heard
                                 or bool(NUMBERED.fullmatch(term))))
                        if sure or short:
                            hits[start, t.end(), term] = Hit(start,t.end(),term,100,sure)
                    if not common or kind != 'acronym':
                        protected.append((start,t.end()))
                if latin and len(regions) < 96 and len(heard) >= 5:
                    regions.append((start, t.end(), norm, False))
                    if (j > i and i and tokens[i-1][0] in chars
                            and not text[tokens[i-1].end():start].strip()):
                        c = tokens[i-1]
                        regions.append((c.start(), t.end(), chars[c[0]][0]+' '+norm, True))
                elif not latin and j > i+3:
                    break
        protected += [m.span() for m in PROTECTED.finditer(text)]
        for start, end, roman, has_han in regions:
            if any(start < b and end > a for a,b in protected):
                continue
            for term, score in self._sounds(roman, has_han, mentioned):
                if key(term) == key(roman) or term.lower() == roman:
                    continue
                # Inexact scores are proposals, never silent replacements.
                hits[start,end,term] = Hit(start,end,term,score,False)
        return sorted(hits.values(), key=lambda h: (h.sure,h.score,h.end-h.start), reverse=True)


def open_index():
    requested = os.getenv('GBOARD_VOICE_TECH_INDEX')
    if requested == 'off':
        return None
    path = Path(requested) if requested else DEFAULT / 'technical/index.json'
    try:
        if not path.is_file() or path.stat().st_size > 4 << 20:
            return None
        data = json.loads(path.read_bytes())
        if data['version'] != VERSION:
            return None
        return TechnicalIndex(data)
    except (OSError, ValueError, KeyError, TypeError, ImportError, AttributeError):
        return None


if __name__ == '__main__':
    from argparse import ArgumentParser
    from .vocabulary import readings, rime_dir
    p = ArgumentParser()
    p.add_argument('terms', type=Path)
    p.add_argument('--output', type=Path, default=DEFAULT/'technical/index.json')
    opts = p.parse_args()
    print('Terms and live hints:', build(opts.terms,opts.output,readings(rime_dir())))
