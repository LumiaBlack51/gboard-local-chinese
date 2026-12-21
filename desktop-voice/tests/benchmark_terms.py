"""Score synthetic term recognition and review choices. No microphone or user dictionary.

Use the installed voice venv. Run synthesize_terms.py once, then use the same
manifest for every run. Compare --source OLD with --source NEW --index INDEX.
Use --replay OLD.jsonl to isolate review changes on frozen old ASR results.
We score written-term recall. The main score ignores case and normalizes
whitespace but require intact ASCII word boundaries and the same spelling.
A candidate hit counts either the default or a selectable whole-sentence
alternative, excluding the original-text button and the save-word buttons.
For acronyms we also count exact capitalization. For control and negative
examples *_tech flags the presence of any technical target in this benchmark.
The separate Whisper second pass and microphone/UI startup are excluded.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unicodedata


def normalize(value, keep_case=False):
    value = ' '.join(unicodedata.normalize('NFKC', value).split())
    return value if keep_case else value.casefold()


def contains(text, target, keep_case=False):
    pattern = re.escape(normalize(target, keep_case))
    if target.isascii():
        pattern = r'(?<![a-zA-Z0-9_])' + pattern + r'(?![a-zA-Z0-9_])'
    return bool(re.search(pattern, normalize(text, keep_case)))


def read(path):
    return [json.loads(s) for s in path.read_text(encoding='utf8').splitlines() if s]


def decode(clips, options, lex):
    """Share weights, never decoder state, across short independent WAVs."""
    from worker import recognize as voice
    import sherpa_onnx as sh

    words = tuple(lex.hotwords()) if not options.no_bias else ()
    phrases = voice._phrases(words)
    control = voice.Control()
    start = time.monotonic()
    acoustic = voice.Acoustic(voice.MODELS, lambda w: voice._recognizer(sh, w),
                              words, control, voice.RATE, voice.SEGMENT_SECONDS,
                              voice.END_SILENCE)
    if acoustic.npu != (options.device == 'npu'):
        raise RuntimeError('Requested encoder unavailable. Refusing to mix CPU and NPU scores.')
    predict = voice._punctuation(sh)
    print(f'{options.device} loaded in {time.monotonic() - start:.3f}s, {len(words)} supplied hotwords',
          file=sys.stderr)
    for n, clip in enumerate(clips):
        path = options.manifest.parent / clip['wav']
        if hashlib.sha256(path.read_bytes()).hexdigest() != clip['sha256']:
            raise ValueError(f"Changed audio for {clip['id']}")
        if n:
            acoustic.reset(phrases)
        start = time.monotonic()
        for chunk in voice._wav(path):
            acoustic.feed(chunk)
        heard = acoustic.feed(final=True)
        elapsed = (time.monotonic() - start) * 1000
        if options.device == 'npu' and (not acoustic.npu or control.meter.encoder != 'npu'):
            raise RuntimeError(f"Fallback on {clip['id']}")
        raw = voice._formatted(heard, predict) if heard else ''
        yield dict(heard=heard, raw=raw, encoder=options.device, decode_ms=round(elapsed, 2))


def replay(clips, path):
    rows = {item['id']: item for item in read(path)}
    for clip in clips:
        old = rows[clip['id']]
        if old['sha256'] != clip['sha256']:
            raise ValueError('Cannot replay different audio')
        yield {k: old[k] for k in ('heard', 'raw', 'encoder')}


def measure(options, private):
    from worker.correct import Lexicon
    from worker.review import review_text

    if options.readings:
        public = private / 'cn_dicts'
        public.mkdir()
        (public / '8105.dict.yaml').symlink_to(options.readings.resolve(strict=True))
    if options.index:
        from worker.technical import open_index
        technical = open_index()
        if technical is None:
            raise RuntimeError('Requested technical index failed to load')
        lex = Lexicon(private, technical=technical)
    else:
        lex = Lexicon(private)
    clips = read(options.manifest)
    if not clips or len({clip['id'] for clip in clips}) != len(clips):
        raise ValueError('Empty or duplicate clip ids')
    data = replay(clips, options.replay) if options.replay else decode(clips, options, lex)
    technical_terms = {clip['target'] for clip in clips if clip['group'] == 'tech'}
    scores = {}
    with options.output.open('w', encoding='utf8') as stream:
        for clip, decoded in zip(clips, data, strict=True):
            raw = decoded['raw']
            t0 = time.monotonic()
            review = review_text(lex, raw)
            review_ms = round(1000 * (time.monotonic() - t0), 3)
            candidates = [review.default] + [sentence for sentence, _ in review.alternatives]
            target = clip['target']
            raw_hit = contains(raw, target)
            best = contains(review.default, target)
            found = any(contains(item, target) for item in candidates)
            flags = dict(raw_hit=raw_hit, default_hit=best, candidate_hit=found,
                         gained=best and not raw_hit, lost=raw_hit and not best)
            if clip['group'] == 'tech' and target.isupper():
                flags.update(acronyms=1, raw_case=contains(raw, target, True),
                             default_case=contains(review.default, target, True),
                             candidate_case=any(contains(c, target, True) for c in candidates))
            if clip['group'] != 'tech':
                flags.update(
                    raw_tech=any(contains(raw, term) for term in technical_terms),
                    default_tech=any(contains(review.default, term) for term in technical_terms),
                    candidate_tech=any(contains(c, t) for c in candidates for t in technical_terms),
                    changed=raw != review.default)
            scores.setdefault(clip['group'], Counter()).update(dict(n=1, **flags))
            row = dict(clip, **decoded, default=review.default, alternatives=candidates[1:],
                       review_ms=review_ms, **flags)
            print(json.dumps(row, ensure_ascii=False), file=stream, flush=True)
    print(json.dumps(scores, ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifest', type=Path)
    p.add_argument('--output', type=Path, required=True, help='Per-clip JSONL report')
    p.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument('--home', type=Path, default=Path.home() / '.local/share/gboard-local-voice')
    p.add_argument('--device', choices=('npu', 'cpu'), default='npu')
    p.add_argument('--readings', type=Path, help='Optional public 8105.dict.yaml, no user snapshots')
    p.add_argument('--index', type=Path, help='Use this technical index for review and hotwords')
    p.add_argument('--no-bias', action='store_true', help='Disable acoustic hotwords only')
    p.add_argument('--replay', type=Path, help='Skip decoding and re-score the raw transcript')
    options = p.parse_args()
    inputs = (options.manifest, options.replay, options.index, options.readings)
    if options.output.resolve() in {f.resolve() for f in inputs if f}:
        p.error('Use a separate output file')
    options.home = options.home.resolve()
    driver = options.home / 'intel-npu-1.39.1'
    if options.device == 'npu' and not options.replay and driver.is_dir():
        libraries = os.getenv('LD_LIBRARY_PATH', '').split(os.pathsep)
        if str(driver) not in libraries:
            os.environ['LD_LIBRARY_PATH'] = os.pathsep.join([str(driver), *filter(None, libraries)])
            os.execv(sys.executable, [sys.executable, '-sB', *sys.argv])
    sys.path.insert(0, str(options.source.resolve()))
    with tempfile.TemporaryDirectory(prefix='voice-term-eval-') as tmp:
        os.environ.update(HOME=tmp, XDG_RUNTIME_DIR=tmp, XDG_CACHE_HOME=tmp, XDG_DATA_HOME=tmp,
                          GBOARD_VOICE_RIME=tmp, GBOARD_VOICE_HOME=str(options.home),
                          GBOARD_VOICE_ENCODER=options.device, OPENVINO_TELEMETRY_OPTOUT='1',
                          OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
        if options.index:
            os.environ['GBOARD_VOICE_TECH_INDEX'] = str(options.index.resolve(strict=True))
        else:
            os.environ['GBOARD_VOICE_TECH_INDEX'] = 'off'
        measure(options, Path(tmp))


if __name__ == '__main__':
    main()
