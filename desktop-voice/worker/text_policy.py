"""Desktop versions of the Android VoiceText and VoicePunctuation policies."""
import re

HAN = r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]"
MARKS = ",.?!、，。？！"
BOUNDARIES = re.compile("([" + re.escape(MARKS + ";:；：\"“”‘’()（）[]【】《》\n") + "])")
ACRONYMS = frozenset((
    "AI API CPU GPU NPU USB PDF DNA RNA NASA USA UK EU UN SQL HTML CSS HTTP HTTPS "
    "URL IP ID PIN GPS RAM ROM SSD HDD RTX GTX DIY FAQ CEO CTO CV"
).split())
NAMES = {s.upper(): s for s in (
    "Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March April "
    "May June July August September October November December English Chinese China America "
    "Europe London Beijing Shanghai Python Java Android GitHub PhD"
).split()}
IDENTIFIER = re.compile("[0-9a-zA-Z_]")
KEEP_EXACT = re.compile(r"://|@|\bwww\.|[0-9][.:/][0-9]")


def normalize(text):
    return re.sub(fr"(?<={HAN}) +(?={HAN})", "", " ".join(text.split()))


def sentence_case(text):
    """Zipformer emits uppercase English. Leave mixed-case text and codes intact."""
    text = normalize(text)
    if text.isupper() and not KEEP_EXACT.search(text):
        def word(m):
            token = m.group()
            if token in ACRONYMS or any(c.isdigit() for c in token):
                return token
            if token == "I" or token.startswith(("I'", "I’")):
                return "I" + token[1:].lower()
            return NAMES.get(token, token.lower())

        text = re.sub(r"[a-zA-Z0-9_]+(?:['’][a-zA-Z]+)*", word, text)
        text = re.sub(r"(^|[.!?。！？]\s*)([a-z])", lambda m: m[0].upper(), text)
    return text


def insertions_only(original, proposed):
    """Only copy predicted marks. Keep spacing, case and every source character."""
    if not proposed or len(proposed) > 2 * len(original) + 16:
        return original
    marks = str.maketrans(",.?!", "，。？！") if re.search(HAN, original) else str.maketrans("，。？！、", ",.?!,")
    out, pos, inserted = [], 0, False
    for char in proposed:
        if char.isspace():
            continue
        if char in MARKS:
            if not pos or inserted:
                return original
            if (pos < len(original) and IDENTIFIER.fullmatch(original[pos - 1])
                    and IDENTIFIER.fullmatch(original[pos])):
                return original
            out.append(char.translate(marks))
            inserted = True
            continue
        while pos < len(original) and original[pos].isspace():
            out.append(original[pos])
            pos += 1
        if pos == len(original) or original[pos].lower() != char.lower():
            return original
        out.append(original[pos])
        pos += 1
        inserted = False
    return "".join(out) if pos == len(original) else original


def punctuate(text, predict):
    if not predict or len(text) > 2048 or KEEP_EXACT.search(text):
        return text
    parts = BOUNDARIES.split(text)
    for index in range(0, len(parts), 2):
        chunk = parts[index]
        core = chunk.strip()
        if len(core) < 2 or re.fullmatch(r"[a-zA-Z0-9_./+-]+", core):
            continue
        try:
            marked = insertions_only(core, predict(core))
        except Exception:
            # A missing or broken punctuation model must never lose the transcript.
            return text
        if index + 1 < len(parts):
            marked = marked.rstrip(MARKS)
        parts[index] = chunk.replace(core, marked, 1)
    return "".join(parts)


def finish(text):
    if not text or len(text) > 2048 or KEEP_EXACT.search(text):
        return text
    body = text.rstrip("\"”’）)]】》")
    if not body or body[-1] in MARKS + "…:;：；":
        return text
    if re.search(HAN, body):
        mark = "？" if body.endswith(("吗", "呢", "么", "是不是", "好不好", "行不行", "对不对")) else "。"
    else:
        if " " not in body and any(c.isdigit() for c in body):
            return text
        question = re.match(r"(?i)^(what|where|when|why|who|whose|which|how)\b|"
                            r"^(can|could|would|will|shall|should|do|does|did|is|are|was|were|have|has)"
                            r"\s+(I|you|we|they|he|she|it|this|that|there)\b", body)
        mark = "?" if question else "."
    return body + mark + text[len(body):]


def blocks(text, size=1600):
    """Lossless chunks below the punctuation model's limit, favoring sentence ends."""
    start = 0
    while len(text) - start > size:
        limit = start + size
        cut = max(text.rfind(mark, start + size // 2, limit) for mark in '。！？!?；;，,\n')
        if cut < 0:
            cut = text.rfind(' ', start + size // 2, limit)
        end = limit if cut < 0 else cut + 1
        yield text[start:end]
        start = end
    if text[start:]:
        yield text[start:]
