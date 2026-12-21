"""Bounded, on-demand dictation. No ML imports until the first non-silent packet."""
from array import array
from dataclasses import dataclass
import re
import unicodedata

from . import text_policy as policy
from .vocabulary import TERM

FRAME = 640  # 20 ms PCM16 mono at 16 kHz
WINDOW = 300 * FRAME


def silent(pcm):
    data = array('h', pcm)
    return not data or (max(data) < 4 and min(data) > -4)


def _cut(pcm):
    # Prefer a real pause. If the mic has a noise floor, choose a local
    # minimum near the end. Never remove any samples at a boundary.
    if silent(pcm):
        return WINDOW
    last = None
    start = None
    quiet = []
    for pos in range(WINDOW // 2, WINDOW, FRAME):
        frame = array('h', pcm[pos:pos + FRAME])
        peak = max(max(frame), -min(frame))
        if peak < 4:
            if start is None:
                start = pos
            if pos + FRAME - start >= 10 * FRAME:
                last = (start + pos + FRAME) // 2
        else:
            start = None
        quiet.append(sum(x*x for x in frame))
    if last:
        return last
    # Compare 80 ms intervals with the mean frame energy, not a fixed
    # microphone threshold. Weak speech is still decoded on both sides.
    energy, i = min((sum(quiet[i:i+4]), -i) for i in range(50, len(quiet)-3))
    if energy * len(quiet) < sum(quiet):
        return WINDOW // 2 + (2-i) * FRAME
    return WINDOW


def windows(chunks):
    pending = bytearray()
    for chunk in chunks:
        pending.extend(chunk)
        while len(pending) > WINDOW:
            cut = _cut(pending[:WINDOW])
            yield bytes(pending[:cut])
            del pending[:cut]
    if len(pending) % 2:
        raise ValueError('Incomplete PCM sample')
    if pending:
        yield bytes(pending)


def possible_echo(text, hints):
    """Look for a run of complete, consecutive prompt entries, not individual terms."""
    def words(value):
        return ' '.join(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', value).casefold()))

    # Script boundaries may have no spaces in a bilingual transcript.
    separated = re.sub(fr'({policy.HAN})(?=[a-zA-Z])', r'\1 ', text)
    separated = re.sub(fr'([a-zA-Z])(?={policy.HAN})', r'\1 ', separated)
    recognized = ' ' + words(separated) + ' '
    phrases = list(map(words, hints))
    return any(all(phrases[i:i + 4]) and ' ' + ' '.join(phrases[i:i + 4]) + ' ' in recognized
               for i in range(len(phrases) - 3))


@dataclass
class Reading:
    text: str
    alternative: str = ''
    confirm: bool = False


def checked(decode, pcm, hints, shorter, bias):
    first, _ = decode(pcm, bias=bias)
    if not possible_echo(first, hints):
        return Reading(first)
    # A smaller public context can recover terms that an unprompted
    # second pass would lose. Do not feed a possible copy into learning.
    retry, _ = decode(pcm, context=shorter)
    if not retry.strip() or possible_echo(retry, hints):
        retry, _ = decode(pcm, without_context=True)
    if not retry.strip() or possible_echo(retry, hints):
        # The user may have actually dictated a list. Never auto-submit it.
        return Reading(retry.strip() or first, confirm=True)
    if re.findall(r'\d+', retry) != re.findall(r'\d+', first):
        return Reading(retry, confirm=True)
    return Reading(retry, first)


def terms(lex):
    if lex is None:
        return (), ()
    public = [w for w in lex.technical.hotwords[:32] if TERM.fullmatch(w)] if lex.technical else []
    # Personal words participate in scoring only. They never go into the
    # system prompt. Keep context-sensitive corrections in the review stage.
    local = [w for w in lex.hotwords() if w in lex.hot and len(w) >= 2 and TERM.fullmatch(w)]
    return tuple(public), tuple(local[:64])


class Bias:
    """Only change a close decision. Never force a word, language or EOS."""
    def __init__(self, tok, public, local):
        self.tok = tok
        self.english = tok.encode(' English').ids[0]
        self.chinese = tok.encode(' Chinese').ids[0]
        self.marker = tok.token_to_id('<asr_text>')
        self.next = {}
        self.acronyms = {}
        self.starts = set()
        for word in (*public, *local):
            for spelling in (word, ' ' + word):
                seq = tok.encode(spelling).ids
                if not 1 <= len(seq) <= 10:
                    continue
                if len(seq) == 1 and re.fullmatch('[A-Z]{3,6}', word):
                    self.acronyms[seq[0]] = word
                # A full word at a Chinese/English transition can compete
                # with a translation. Do not boost subword fragments.
                if (' ' in word and len(word.split()[0]) >= 4 and
                        tok.decode([seq[0]]).strip() == word.split()[0]):
                    self.starts.add(seq[0])
                # Favor completion after the user has already spoken a
                # matching prefix. Never boost a generic first syllable.
                for i in range(1, len(seq)):
                    self.next.setdefault(tuple(seq[:i]), set()).add(seq[i])
                if len(seq) == 1 and word in local:
                    self.next.setdefault((), set()).add(seq[0])

    def __call__(self, scores, result):
        if len(result) == 1:
            if scores.argmax() == self.english:
                scores[self.chinese] += 2.25
            return
        if self.marker not in result:
            return
        top = int(scores.argmax())
        heard = self.tok.decode([top]).strip()
        candidates = {}
        if not heard or not heard.isalnum():
            return
        if re.fullmatch(policy.HAN + '+', heard):
            candidates.update(dict.fromkeys(self.starts, .75))
        if re.fullmatch('[A-Z]{2,6}', heard):
            for token, word in self.acronyms.items():
                if word.startswith(heard[0]) and abs(len(heard)-len(word)) <= 1:
                    candidates[token] = 2.25
        for size in range(min(9, len(result)) + 1):
            key = tuple(result[-size:]) if size else ()
            for token in self.next.get(key, ()):
                candidates[token] = max(candidates.get(token, 0), 1.0 if size else .5)
        for token, amount in candidates.items():
            scores[token] += amount


def _pauses(pcm):
    """Leading, trailing and longest interior quiet interval in milliseconds.

    Use 10 ms frames and a relative floor so steady mic noise need not be
    digitally silent. This measurement never gates or discards any speech.
    """
    samples = array('h', pcm)
    power = [sum(x*x for x in samples[i:i+160]) / 160
             for i in range(0, len(samples)-159, 160)]
    if not power:
        return 0, 0, 0
    ordered = sorted(power)
    voice, noise = ordered[len(power)*9//10], ordered[len(power)//10]
    floor = max(16, min(voice/10, max(voice/400, noise*3)))
    active = [i for i, value in enumerate(power) if value >= floor]
    if not active:
        return len(power)*10, len(power)*10, 0
    interior = max((b-a-1 for a, b in zip(active, active[1:])), default=0)
    return active[0]*10, (len(power)-active[-1]-1)*10, interior*10


# Only a complete glossary phrase, never an arbitrary English sentence.
_TERM_BREAK = re.compile(fr'(?<={policy.HAN})。 *([A-Za-z]+(?: +[A-Za-z]+){{1,4}})(?=[，。！？,!?]|\.(?!\w)|$)')


def _term_join(text, technical, pause):
    if technical is None or pause >= 300:
        return text

    def replace(match):
        entry = technical.exact.get(match[1].lower())
        if entry and entry[1] == 'phrase':
            return ' ' + match[1]
        return match[0]

    return _TERM_BREAK.sub(replace, text)


def _boundary(left, right, gap):
    """Return the previous segment with its separator, using both sides of a cut."""
    if (gap >= 500 or len(left) < 2 or left[-1] not in '。.'
            or not left[-2].isalnum() or not right or not right[0].isalnum()):
        return left + ' '
    body = left[:-1]
    if left.endswith('.'):
        # Preserve dotted abbreviations, addresses, version numbers, and initials.
        last = body.split()[-1]
        if (len(last) == 1 or '.' in last or '/' in last or '@' in last
                or (body[-1].isdigit() and right[0].isdigit())):
            return left + ' '
    if gap >= 350:
        return body + ('，' if re.search(policy.HAN, body[-1]+right[0]) else ', ')
    return body + ' '


def formatted(text):
    # Qwen predicts case and punctuation directly, including all-caps
    # identifiers that would be lowercased by the Zipformer text policy.
    return policy.finish(policy.normalize(text))


def transcript(chunks, load, control, fallback, partial=None, *, lexicon=lambda: None):
    """Capture runs concurrently with load. Keep only the current PCM window."""
    model = None
    failed = False
    parts = []
    alternate = []
    gap = 0

    def packets():
        nonlocal model, failed
        for pcm in chunks:
            control.check()
            if not failed and model is None and not silent(pcm):
                try:
                    model = load()
                except Exception:
                    control.check()
                    failed = True
            yield pcm

    for pcm in windows(packets()):
        control.check()
        if silent(pcm):
            gap += len(pcm) // 32
            continue
        pcm = pcm.ljust(FRAME, b'\0')
        reading = None
        if not failed:
            try:
                reading = model(pcm)
                control.meter.encoder = 'qwen-npu'
                control.meter.npu_state('ok')
            except Exception:
                control.check()
                failed = True
                model = None
        if failed:
            control.meter.encoder = 'fallback'
            control.meter.npu_state('failed')
            reading = Reading(fallback(pcm))
        control.check()
        text = policy.normalize(reading.text)
        if not text:
            gap += len(pcm) // 32
            continue
        if reading.confirm:
            control.meter.confirm = True
        term_break = _TERM_BREAK.search(text)
        if not parts and len(pcm) < WINDOW // 2 and not term_break:
            # A short first window is necessarily the last window.
            leading = trailing = interior = 0
        else:
            leading, trailing, interior = _pauses(pcm)
        if term_break:
            lex = lexicon()
            text = _term_join(text, lex.technical if lex else None, interior)
        other = reading.alternative or text
        if parts:
            parts[-1] = _boundary(parts[-1], text, gap + leading)
            alternate[-1] = _boundary(alternate[-1], other, gap + leading)
        parts.append(text)
        alternate.append(other)
        gap = trailing
        if partial:
            # A window-final stop is provisional until the next window arrives.
            recent = policy.normalize(''.join(parts[-4:]))[-200:]
            if len(recent) > 1 and recent[-1] in '。.' and recent[-2].isalnum():
                recent = recent[:-1]
            partial(recent)
    control.check()
    return Reading(formatted(''.join(parts)),
                   formatted(''.join(alternate)) if alternate != parts else '',
                   control.meter.confirm)
