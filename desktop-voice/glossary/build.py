#!/usr/bin/env python3
"""Build a reproducible, local English technical glossary from licensed sources."""
import argparse
import ast
from collections import Counter, defaultdict
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import tarfile
import tempfile
import tokenize
import urllib.error
import urllib.request


MANIFEST = json.loads(Path(__file__).with_name("sources.json").read_text(encoding="utf-8"))
MAX_FILE = 16 * 1024 * 1024
PHRASE = re.compile(r"[A-Za-z]+(?: [A-Za-z]+){1,4}")
INITIALS = re.compile(r"(?:[A-Z]{2,8}|[A-Z]{1,4}\d[A-Z]{1,4})")
NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{1,31}")
# Exclude sentence fragments and Python syntax from free-text extraction.
STOP = set("""
a about above after again all already also always an and another any are around as assert at
available back bad be because been before being below best better both but by can cannot
cases common could current currently def did different do does down each either else enough
etc even every example except existing expected false few first following foo for from full
functionality get gets getting given go good had has have having he here how however if
ignore import in into is it its itself just keep last later least less like makes many may
me might more most much must my need needed needs new next no non not now of ok old on one
only options or other our out over particular passed perform possible previous provided put
rather real really required result return same second see self should show simply since
single so some something special still such sure take than that the their them then there
these they this those through to too true try two under until up us use used uses using
usually very want was way we well were what when where whether which while who why will
with without work would you your note todo xxx fix hack label fixme readme mypy func
""".split())


def atomic(path, data):
    if path.is_symlink():
        raise ValueError(f"Refusing to replace a symbolic link: {path}")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def download(url):
    # A public mirror may close an idle TLS session. A retry never bypasses
    # verification and cannot replace an existing cache file.
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=20) as src:
                if not src.url.startswith("https://"):
                    raise ValueError("Expected HTTPS for glossary source")
                return src.read(MAX_FILE + 1)
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == 2:
                raise
        except (OSError, http.client.IncompleteRead):
            if attempt == 2:
                raise


def fetch(cache, name, spec, offline):
    path = cache / name
    exists = path.is_file()
    if exists:
        with path.open("rb") as src:
            data = src.read(MAX_FILE + 1)
    else:
        if offline:
            raise FileNotFoundError(f"Offline cache missing {path}")
        data = download(spec["url"])
    if len(data) > MAX_FILE or hashlib.sha256(data).hexdigest() != spec["sha256"]:
        raise ValueError(f"SHA-256 verification failed for {name}")
    if not exists:
        atomic(path, data)
    return data


def members(data, pattern):
    # Read only named regular files from the verified archive. Never import
    # downloaded code, execute build hooks or unpack paths into the filesystem.
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        return {m.name: archive.extractfile(m).read().decode("utf-8")
                for m in archive if m.isfile() and re.fullmatch(pattern, m.name)}


def inputs(cache, offline):
    docs, licenses = {}, {}
    for name, spec in MANIFEST.items():
        data = fetch(cache, name, spec, offline)
        if name == "mypy.tar.gz":
            files = members(data, r"mypy-1\.18\.2/(?:LICENSE|mypy/[^/]+\.py)")
            licenses[spec["source"]] = files.pop("mypy-1.18.2/LICENSE")
            docs["compiler"] = files
        elif name == "micropython.tar.gz":
            files = members(data, r"micropython-1\.25\.0/(?:LICENSE|docs/"
                            r"(?:library|reference|development|esp32|esp8266|rp2|pyboard)/[^/]+\.rst)")
            licenses[spec["source"]] = files.pop("micropython-1.25.0/LICENSE")
            docs["hardware"] = files
        elif "LICENSE" in name:
            licenses[spec["source"]] = data.decode("utf-8")
        else:
            docs[name] = data.decode("utf-8")
    if set(licenses) != {spec["source"] for spec in MANIFEST.values()}:
        raise ValueError("Missing source notice")
    return docs, licenses


class Glossary:
    def __init__(self):
        self.terms = {}
        self.sources = defaultdict(set)
        self.support = Counter()

    def add(self, name, kind, weight, source):
        if not valid(name, kind):
            return
        k = name.casefold()
        self.sources[k].add(source)
        # An attested internal capital is stronger casing evidence than title case.
        if k in self.terms:
            original, old_kind, old_weight = self.terms[k]
            if not (kind == "name" and re.search("[a-z][A-Z]", name)):
                name, kind = original, old_kind
            weight = max(weight, old_weight)
        self.terms[k] = name, kind, weight

    def rows(self):
        result = []
        for key, (text, kind, score) in self.terms.items():
            origins = self.sources[key]
            if "Local" not in origins:
                score += 12 * (len(origins) - 1)
                score += min(12, self.support[key])
                # Avoid filling the hotword budget with trivial singular/plural pairs.
                if kind == "phrase" and key.endswith("s") and key[:-1] in self.terms:
                    continue
            result.append((text, kind, score, "+".join(sorted(origins))))
        return sorted(result, key=lambda row: (-row[2], row[0].casefold()))


def valid(name, kind):
    if not 2 <= len(name) <= 32 or not name.isascii():
        return False
    if kind == "phrase":
        return bool(PHRASE.fullmatch(name))
    if kind == "acronym":
        return bool(INITIALS.fullmatch(name) and len(name) <= 8)
    return kind == "name" and bool(NAME.fullmatch(name))


def prose_and_classes(code):
    """Parse documentation and comments, never executing the source."""
    tree = ast.parse(code)
    text = [t.string for t in tokenize.generate_tokens(io.StringIO(code).readline)
            if t.type == tokenize.COMMENT]
    classes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            doc = ast.get_docstring(node, clean=False)
            if doc:
                text.append(doc)
        if isinstance(node, ast.ClassDef):
            classes.add(" ".join(re.findall("[A-Z][a-z]+", node.name)).lower())
    return "\n".join(text), classes


def ngrams(text):
    for match in re.finditer(r"(?<!\w)[A-Za-z]+(?: [A-Za-z]+)+(?!\w)", text):
        words = match.group().lower().split()
        for n in (2, 3):
            for i in range(len(words) - n + 1):
                span = words[i:i+n]
                if min(map(len, span)) >= 3 and not STOP.intersection(span):
                    yield " ".join(span)


def initialisms(terms, documents, source):
    # Count each document once. Discard pin numbers, constant names and codes
    # with surrounding punctuation typical of identifiers.
    hits = Counter()
    for doc in documents:
        hits.update(set(re.findall(r"(?<![\w.])(?:[A-Z]{3,6}|[A-Z]{1,4}\d[A-Z]{1,4})(?!\w)", doc)))
    for token, frequency in hits.items():
        if frequency >= 3 and token.lower() not in STOP:
            terms.add(token, "acronym", min(84, 51 + 2 * frequency), source)


def curated(terms, docs, vocabulary, evidence):
    # The hardware API index is a toctree of machine class reference pages.
    index = docs["hardware"]["micropython-1.25.0/docs/library/machine.rst"]
    for word in re.findall(r"(?m)^ +machine\.([A-Z0-9]+)\.rst$", index):
        terms.add(word, "acronym", 90, "MicroPython")
    # Bold lead terms in the RTOS network feature list are protocol names.
    for name in re.findall(r"(?m)^\* \*\*([A-Za-z0-9]+)\*\*", docs["zephyr-network.rst"]):
        terms.add(name, "acronym" if name.isupper() else "name", 87, "Zephyr")
    for word in re.findall(r"(?m)^   ([a-zA-Z]+(?: [a-zA-Z]+){1,3})$", docs["zephyr-glossary.rst"]):
        terms.add(word, "phrase", 64, "Zephyr")
    for doc in (docs["zephyr-glossary.rst"], docs["zephyr-intro.rst"], docs["zephyr-network.rst"]):
        for word in re.findall(r"(?<![\w.])[A-Z]{3,6}(?!\w)", doc):
            if word.lower() not in STOP:
                terms.add(word, "acronym", 58, "Zephyr")

    # Compiler glossary labels and emphasized multiword definitions.
    for line in docs["rustc-glossary.md"].splitlines():
        if not line.startswith("<span"):
            continue
        heading = re.search(r">([A-Z]{2,6})</span>", line)
        if heading:
            terms.add(heading[1], "acronym", 44, "Rustc")
        for name in re.findall(r"_([a-z]+(?: [a-z]+){1,3})_", line):
            if not STOP.intersection(name.split()):
                terms.add(name, "phrase", 73, "Rustc")

    # Require independent support for the spelling of each word in community
    # phrases. Otherwise a typo in one glossary would become a hotword.
    word_freq = Counter(word for term in vocabulary for word in set(term.lower().split()))
    for term, glosses in vocabulary.items():
        phrase = term.lower().replace("-", " ")
        if " " in term and all(w in evidence or word_freq[w] > 1 or len(w) <= 2 for w in phrase.split()):
            terms.add(phrase, "phrase", 63, "ProgramVocabulary")
        elif term.isupper() and term.lower() not in STOP:
            terms.add(term, "acronym", 73 if len(term) > 2 else 58, "ProgramVocabulary")
            for gloss in glosses:
                if gloss.isascii() and " " in gloss:
                    terms.add(gloss.lower().replace("-", " "), "phrase", 66, "ProgramVocabulary")
        elif re.search(r"[a-z][A-Z]", term):
            terms.add(term, "name", 67, "ProgramVocabulary")

    vocabulary_keys = {word.lower() for word in vocabulary}
    for file in ("cspell-software-tools.txt", "cspell-software-terms.txt"):
        for line in docs[file].splitlines():
            word = line.partition("#")[0].strip()
            if len(word) < 3 or word.lower() in STOP:
                continue
            if word.isupper() and len(word) <= 6:
                terms.add(word, "acronym", 45, "CSpell")
            elif re.search("[a-z][A-Z]", word) or (word.istitle() and word.lower() in vocabulary_keys):
                terms.add(word, "name", 61 if word.lower() in vocabulary_keys else 47, "CSpell")


def extract(docs):
    terms = Glossary()
    vocabulary = {k: v for section in json.loads(docs["sakura-vocabulary.json"]).values()
                  for k, v in section.items()}
    # Technical headwords and class identifiers are corroboration, not output
    # by themselves. A phrase must occur in ordinary prose across source files.
    anchors = set(re.findall("[a-z]{3,}", " ".join(vocabulary).lower()))
    evidence = set()
    classes = set()
    comments = []
    for code in docs["compiler"].values():
        prose, names = prose_and_classes(code)
        classes.update(names)
        comments.append(prose)
    anchors.update(" ".join(classes).split())
    hardware = list(docs["hardware"].values())
    counts, frequency = Counter(), Counter()
    for doc in comments + hardware:
        words = set(re.findall("[A-Za-z]+", doc.lower()))
        evidence.update(words)
        terms.support.update(words)
    for doc in comments:
        phrases = Counter(ngrams(doc))
        counts.update(phrases)
        frequency.update(phrases.keys())

    curated(terms, docs, vocabulary, evidence)
    initialisms(terms, hardware, "MicroPython")
    initialisms(terms, comments, "Mypy")
    initialisms(terms, docs["rustc-glossary.md"].splitlines(), "Rustc")
    # A shorter phrase also attested as the head of a curated compound term
    # gets additional weight. The shorter phrase must still occur in the corpus.
    heads = {" ".join(k.split()[-2:]) for k in terms.terms if len(k.split()) >= 3}
    for phrase, count in counts.items():
        n = frequency[phrase]
        if n < 2 or count < 3 or not anchors.issuperset(phrase.split()):
            continue
        if n < 3 and phrase not in classes and phrase not in heads and phrase not in terms.terms:
            continue
        weight = 39 + min(28, n * 3) + min(21, count // 2)
        if phrase in classes or phrase in heads:
            weight += 28
        terms.add(phrase, "phrase", weight, "Mypy")
    return terms


def extra(terms, path):
    """Read a UTF-8 term list or a strict, local three-column TSV."""
    for i, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        fields = raw.split("\t")
        word = " ".join(fields[0].split())
        if len(fields) == 1:
            kind = "phrase" if " " in word else "acronym" if INITIALS.fullmatch(word) else "name"
            weight = 120
        elif len(fields) == 3 and re.fullmatch("[1-9][0-9]{0,3}", fields[2]):
            kind, weight = fields[1], int(fields[2])
        else:
            raise ValueError(f"{path}:{i}: expected a term or term<TAB>kind<TAB>weight")
        if not valid(word, kind):
            raise ValueError(f"{path}:{i}: invalid term or kind")
        terms.terms[word.lower()] = word, kind, weight
        terms.sources[word.lower()].add("Local")


def build(cache, output, offline=False, local=()):
    protected = {p.resolve() for p in local} | {(cache / k).resolve() for k in MANIFEST}
    notices = output.with_suffix(".notices.txt")
    if output == notices or protected.intersection((output.resolve(), notices.resolve())):
        raise ValueError("Choose distinct input and output files")
    docs, licenses = inputs(cache, offline)
    terms = extract(docs)
    for path in local:
        extra(terms, path)
    rows = terms.rows()
    if not rows or len(rows) > 6000:
        raise ValueError("Expected between 1 and 6000 unique terms")
    data = "".join("\t".join(map(str, row)) + "\n" for row in rows)
    notices_text = [
        "Derived technical vocabulary. Changes include term extraction, normalization, "
        "deduplication and ranking. Optional Local entries come from the operator.",
        "Source files and checksums", json.dumps(MANIFEST, indent=2),
    ]
    for name, text in sorted(licenses.items()):
        notices_text.extend((name, text))
    atomic(notices, "\n\n".join(notices_text).encode("utf-8"))
    atomic(output, data.encode("utf-8"))
    return len(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", action="store_true", help="verify cache without network access")
    parser.add_argument("--extra", type=Path, action="append", default=[], help="local TXT or TSV, repeatable")
    args = parser.parse_args()
    try:
        count = build(args.cache, args.output, args.offline, args.extra)
    except (OSError, ValueError, http.client.IncompleteRead, tarfile.TarError) as error:
        parser.error(str(error))
    print(f"Built {count} terms in {args.output}")
