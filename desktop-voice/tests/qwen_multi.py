"""Join four frozen clips per recording. Compare windowing without annotated cuts."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time

from benchmark_terms import contains
from compare_asr import NPU_BUSY, corpus, load
from qwen_session import FRAME, silent, possible_echo


def pause_windows(stream, seconds):
    """Prefer the middle of the last quiet interval inside a full window."""
    maximum = seconds * 32000
    if maximum < 2 * FRAME:
        raise ValueError('Invalid window')
    pending = bytearray()
    for chunk in stream:
        pending.extend(chunk)
        while len(pending) > maximum:
            cut = maximum
            start = None
            for i in range(maximum // 2, maximum, FRAME):
                if silent(pending[i:i + FRAME]):
                    if start is None:
                        start = i
                    if i + FRAME - start >= 10 * FRAME:
                        cut = (start + i + FRAME) // 2
                else:
                    start = None
            yield bytes(pending[:cut])
            del pending[:cut]
    if pending:
        yield bytes(pending)


def recordings(data):
    gap = bytes(12800)
    for i in range(20):
        j = (i + 10) % 20
        items = [data[k] for k in (i, j + 40, i + 20, j + 60)]
        terms = [item['target'] for item, _ in items]
        if any(contains(a, b) for k, a in enumerate(terms) for m, b in enumerate(terms) if k != m):
            raise ValueError('Overlapping labels')
        yield [item for item, _ in items], gap.join(pcm for _, pcm in items)


def run(args, tmp):
    from worker import recognize as voice
    from worker.correct import Lexicon
    from worker.review import review_text
    from worker.technical import open_index
    from qwen_session import transcribe

    public = tmp / 'cn_dicts'
    public.mkdir()
    (public / '8105.dict.yaml').symlink_to(args.readings.resolve(strict=True))
    index = open_index()
    lex = Lexicon(tmp, technical=index)
    hints = '' if args.no_hints else ','.join(index.hotwords[:32])
    data = list(recordings(corpus(args.directory, args.home)))
    model, _ = load(args.name, args.home, args.directory, lex, hints)
    model(b''.join(voice._wav(args.home / 'models/mixed.wav')))
    rows = []
    checks = []
    before = int(NPU_BUSY.read_text())
    for prompts, pcm in data:
        start, cpu = time.monotonic(), time.process_time()
        if args.name in ('qwen-w8', 'qwen-demand'):
            def checked(audio):
                text, stop = model(audio)
                if args.check_echo and possible_echo(text, hints):
                    alternative, _ = model(audio, without_context=True)
                    checks.append(dict(original=text, alternative=alternative))
                return text, stop
            parts = transcribe([pcm], lambda: checked, splitter=pause_windows)
        else:
            parts = [model(pcm)[0]]
            if args.name == 'qwen-live' and (model.last.alternative or model.last.confirm):
                checks.append(dict(original=model.last.alternative, primary=model.last.text,
                                   confirm=model.last.confirm))
        heard = ' '.join(parts)
        raw = heard if args.name == 'qwen-live' else voice._formatted(heard, None)
        default = review_text(lex, raw).default
        ms = round(1000 * (time.monotonic() - start), 2)
        cpu_ms = round(1000 * (time.process_time() - cpu), 2)
        scores = [dict(id=p['id'], target=p['target'], group=p['group'],
                       mixed='|' in p['prompt'] and p['group'] == 'tech',
                       hit=contains(default, p['target'])) for p in prompts]
        rows.append(dict(scores=scores, parts=parts, default=default, audio_ms=len(pcm)/32,
                         wall_ms=ms, cpu_ms=cpu_ms))
        if args.name == 'qwen-live':
            rows[-1]['calls'] = model.calls
    busy = int(NPU_BUSY.read_text()) - before
    if busy <= 0:
        raise ValueError('No NPU activity')
    items = [i for r in rows for i in r['scores']]
    stats = dict(hit=sum(i['hit'] for i in items),
                 mixed=sum(i['hit'] for i in items if i['mixed']),
                 tech=sum(i['hit'] for i in items if i['group'] == 'tech'),
                 calls=sum(len(r['parts']) for r in rows), npu_busy_us=busy)
    if args.name == 'qwen-live':
        stats['calls'] = sum(r['calls'] for r in rows)
    for key in ('audio_ms', 'cpu_ms', 'wall_ms'):
        stats[key] = round(sum(r[key] for r in rows), 2)
    print(args.name, stats)
    with args.output.open('x') as f:
        json.dump(dict(name=args.name, hints=hints, stats=stats, rows=rows, checks=checks), f, ensure_ascii=False, indent=2)
        f.write('\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('name', choices=['qwen-live', 'qwen-demand', 'qwen-w8', 'genai-06', 'genai-17'])
    parser.add_argument('output', type=Path)
    parser.add_argument('--check-echo', action='store_true')
    parser.add_argument('--no-hints', action='store_true')
    args = parser.parse_args()
    if args.name == 'qwen-live' and (args.no_hints or args.check_echo):
        parser.error('qwen-live always uses built-in hints and echo protection')
    if args.check_echo and (args.no_hints or args.name.startswith('genai-')):
        parser.error('--check-echo requires the custom NPU decoder and hotwords')
    args.home = Path.home() / '.local/share/gboard-local-voice'
    args.readings = Path.home() / '.local/share/fcitx5/rime/cn_dicts/8105.dict.yaml'
    with tempfile.TemporaryDirectory(prefix='compare-multi-') as tmp:
        os.environ.update(HOME=tmp, XDG_RUNTIME_DIR=tmp, XDG_CACHE_HOME=tmp, XDG_DATA_HOME=tmp,
                          GBOARD_VOICE_RIME=tmp, GBOARD_VOICE_HOME=str(args.home),
                          GBOARD_VOICE_TECH_INDEX=str(args.home / 'technical/index.json'))
        run(args, Path(tmp))
