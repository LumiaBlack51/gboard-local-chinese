"""Run one model on the frozen synthetic 80-clip corpus. No input device or network."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
import unicodedata

from benchmark_terms import contains, read
from synthesize_terms import cases

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
WHISPER = {'tiny', 'base', 'small', 'turbo-int8'}
COMPACT = {'qwen-bank', 'qwen-window', 'qwen-w8', 'qwen-shared', 'qwen-adaptive', 'qwen-lazy'}
QWEN_TRIALS = COMPACT | {'qwen-live', 'genai-06', 'genai-17'}
NPU = QWEN_TRIALS | (WHISPER - {'turbo-int8'}) | {'zipformer', 'sense-npu', 'qwen-hybrid', 'qwen-npu', 'qwen-demand'}
MODELS = NPU | WHISPER | {'xasr', 'sense', 'paraformer', 'qwen', 'qwen-reference'}
NPU_BUSY = Path('/sys/class/accel/accel0/device/npu_busy_time_us')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def corpus(directory, home, validation=None):
    from worker.recognize import _wav

    reference = json.loads((HERE / 'technical-results.json').read_text())
    if sha(home / 'technical/terms.tsv') != reference['glossary_sha256']:
        raise ValueError('Changed glossary')
    data = []
    prompts, samples = cases(), reference['samples']
    if validation is not None:
        from qwen_validation import cases as held_out
        directory = validation
        prompts = held_out()
        samples = read(HERE / 'asr80/compact/validation/manifest.jsonl')
    for prompt, prev, row in zip(prompts, samples, read(directory / 'manifest.jsonl'), strict=True):
        file = directory / prompt['wav']
        if (not prompt.items() <= row.items() or not all(row[k] == prev[k] for k in ('id', 'target', 'sha256'))
                or sha(file) != prev['sha256']):
            raise ValueError('Changed benchmark ' + prompt['id'])
        data.append((prompt, b''.join(_wav(file))))
    return data


def load(name, home, directory, lex, hints):
    from worker import recognize as voice
    root = directory / 'models' / name
    if name == 'qwen-live':
        from worker import qwen, qwen_npu
        model = qwen_npu.open_model(home / 'models/qwen-w8', lambda: lex, lambda: None)

        def live(pcm):
            live.calls = 0

            def segment(chunk):
                live.calls += 1
                return model(chunk)

            def fail(_):
                raise RuntimeError('Unexpected fallback')
            result = qwen.transcript((pcm[i:i+3200] for i in range(0, len(pcm), 3200)),
                                      lambda: segment, voice.Control(), fail, lexicon=lambda: lex)
            live.last = result
            return result.text, None
        return live, None
    if name in ('genai-06', 'genai-17'):
        from qwen_genai import load as genai
        return genai(directory, hints, '0.6' if name == 'genai-06' else '1.7')
    if name in COMPACT:
        import qwen_compact
        if name == 'qwen-w8':
            return qwen_compact.q.load(directory, hints, direct=True, version=qwen_compact.FAST)
        return qwen_compact.load(directory, hints,
                                 adaptive=name in ('qwen-adaptive', 'qwen-window', 'qwen-lazy'),
                                 original_audio=name in ('qwen-bank', 'qwen-window', 'qwen-lazy'),
                                 lazy=name == 'qwen-lazy')
    if name in ('qwen-npu', 'qwen-demand'):
        import qwen_decoder_npu
        return qwen_decoder_npu.load(directory, hints, direct=name == 'qwen-demand')
    if name in ('qwen-hybrid', 'qwen-reference'):
        import qwen_hybrid
        return qwen_hybrid.load(directory, hints, npu=name == 'qwen-hybrid')
    if name == 'sense-npu':
        import sense_npu
        return sense_npu.load(directory)
    if name in WHISPER:
        import openvino_genai
        from npu.__main__ import _decode
        cache = directory / 'compiled' / name
        cache.mkdir(parents=True, exist_ok=True)
        if name == 'tiny':
            root = home / 'models/whisper-npu'
        if name == 'turbo-int8':
            # This NPU driver timed out on the demo. Keep this experiment on CPU.
            pipeline = openvino_genai.WhisperPipeline(str(root), 'CPU', INFERENCE_NUM_THREADS=1,
                                                      NUM_STREAMS='1')
        else:
            pipeline = openvino_genai.WhisperPipeline(str(root), 'NPU', CACHE_DIR=str(cache))

        def whisper(pcm):
            return _decode(pipeline, pcm), None
        return whisper, None

    import sherpa_onnx as sh
    import numpy as np
    if name == 'xasr':
        import re
        options = {}
        if hints:
            # The deployment package exports pieces in ID order but no BPE scores.
            # Approximate merge priority with inverse ID only for the hotword list.
            vocab = Path(os.environ['XDG_RUNTIME_DIR']) / 'xasr.vocab'
            pieces = (root / 'tokens.txt').read_text().splitlines()
            with vocab.open('x') as handle:
                for line in pieces:
                    symbol, index = line.rsplit(maxsplit=1)
                    print(symbol, -int(index), sep='\t', file=handle)
            options.update(modeling_unit='bpe', bpe_vocab=str(vocab), hotwords_score=1.5,
                           max_active_paths=4)
        recognizer = sh.OnlineRecognizer.from_transducer(
            tokens=str(root / 'tokens.txt'), encoder=str(root / 'encoder-480ms.onnx'),
            decoder=str(root / 'decoder-480ms.onnx'), joiner=str(root / 'joiner-480ms.onnx'),
            num_threads=1, provider='cpu', model_type='zipformer2', sample_rate=voice.RATE,
            feature_dim=80, enable_endpoint_detection=False, **options,
            decoding_method='modified_beam_search' if hints else 'greedy_search')
        cjk = r'[\u3400-\u9fff，。！？：；、]'
        spaces = re.compile(rf'(?<={cjk})\s+(?={cjk})|\s+(?=[,.!?;:%)\]}}])')

        def xasr(pcm):
            stream = recognizer.create_stream(hotwords=hints.replace(',', '/') or None)
            for i in range(0, len(pcm), voice.CHUNK):
                frame = np.frombuffer(pcm[i:i+voice.CHUNK], dtype='<i2')
                stream.accept_waveform(voice.RATE, frame.astype(np.float32) / 32768)
                while recognizer.is_ready(stream):
                    recognizer.decode_stream(stream)
            stop = time.perf_counter()
            # Flush the last partial chunk and the encoder's right context.
            stream.accept_waveform(voice.RATE, np.zeros(voice.RATE, np.float32))
            stream.input_finished()
            while recognizer.is_ready(stream):
                recognizer.decode_stream(stream)
            return spaces.sub('', recognizer.get_result(stream)), stop
        return xasr, None
    if name in ('zipformer', 'paraformer'):
        predict = voice._punctuation(sh)
        if predict is None:
            raise RuntimeError('Missing CT punctuation')
    else:
        predict = None
    if name == 'zipformer':
        words = tuple(lex.hotwords())
        phrases = voice._phrases(words)
        control = voice.Control()
        model = voice.Acoustic(voice.MODELS, lambda w: voice._recognizer(sh, w), words,
                               control, voice.RATE, voice.SEGMENT_SECONDS, voice.END_SILENCE)
        print(len(words), 'Zipformer hotwords', flush=True)

        def streaming(pcm):
            model.reset(phrases)
            for i in range(0, len(pcm), voice.CHUNK):
                model.feed(pcm[i:i+voice.CHUNK])
            stop = time.perf_counter()
            text = model.feed(final=True)
            if not model.npu or control.meter.encoder != 'npu':
                raise RuntimeError('Unexpected CPU fallback')
            return text, stop
        return streaming, predict

    factory = sh.OfflineRecognizer
    if name == 'qwen':
        model = factory.from_qwen3_asr(str(root / 'conv_frontend.onnx'), str(root / 'encoder.int8.onnx'),
                                       str(root / 'decoder.int8.onnx'), str(root / 'tokenizer'),
                                       num_threads=1, provider='cpu', hotwords=hints)
    else:
        files = [str(root / 'model.int8.onnx'), str(root / 'tokens.txt')]
        if name == 'sense':
            model = factory.from_sense_voice(*files, num_threads=1, provider='cpu', use_itn=True)
        elif name == 'paraformer':
            model = factory.from_paraformer(*files, num_threads=1, provider='cpu')
        else:
            raise ValueError(name)

    def offline(pcm):
        stream = model.create_stream()
        stream.accept_waveform(16000, np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768)
        model.decode_stream(stream)
        return stream.result.text, None
    return offline, predict


def canonical(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def score(row, raw, default):
    target = row['target']
    mixed = row['group'] == 'tech' and '|' in row['prompt']
    flags = dict(raw_hit=contains(raw, target), hit=contains(default, target))
    if mixed:
        # The English span is the only part between the Mandarin carriers.
        before, _, *after = row['prompt'].split('|')
        expected = before + target + ''.join(after)
        flags['mixed_exact'] = flags['hit'] and canonical(default) == canonical(expected)
    return flags


def summary(rows):
    stats = {}
    for group in ('tech', 'mixed', 'control', 'negative', 'all'):
        subset = [r for r in rows if group == 'all' or r['group'] == group
                  or (group == 'mixed' and 'mixed_exact' in r)]
        stats[group] = {k: sum(r[k] for r in subset) for k in ('raw_hit', 'hit')}
        stats[group]['n'] = len(subset)
    stats['mixed']['exact'] = sum(r.get('mixed_exact', False) for r in rows)
    audio = sum(r['audio_ms'] for r in rows)
    wall = sum(r['wall_ms'] for r in rows)
    cpu = sum(r['cpu_ms'] for r in rows)
    stats.update(audio_s=round(audio / 1000, 3), wall_s=round(wall / 1000, 3),
                 cpu_s=round(cpu / 1000, 3), cpu_per_min=round(60 * cpu / audio, 3),
                 core_pct=round(100 * cpu / wall, 1), rtf=round(wall / audio, 4))
    for key in ('wall_ms', 'end_ms'):
        times = sorted(r[key] for r in rows)
        stats[key] = dict(median=round(statistics.median(times), 2),
                          p95=times[math.ceil(.95 * len(times))-1])
    return stats


def run(args, tmp):
    from worker import recognize as voice
    from worker.correct import Lexicon
    from worker.review import review_text
    from worker.technical import open_index

    data = [] if args.prepare else corpus(args.directory, args.home, args.validation)
    public = tmp / 'cn_dicts'
    public.mkdir()
    (public / '8105.dict.yaml').symlink_to(args.readings.resolve(strict=True))
    index = open_index()
    if index is None:
        raise RuntimeError('Technical dictionary unavailable')
    lex = Lexicon(tmp, technical=index)
    if args.short_demo:
        clip = args.directory / next(cases())['wav']
        if sha(clip) != json.loads((HERE / 'technical-results.json').read_text())['samples'][0]['sha256']:
            raise ValueError('Changed startup audio')
        sample = b''.join(voice._wav(clip))
    else:
        sample = b''.join(voice._wav(args.home / 'models/mixed.wav'))
    print('Loading', args.name, flush=True)
    start = time.perf_counter()
    cpu = time.process_time()
    hints = ','.join(index.hotwords[:32]) if args.hints else ''
    decode, predict = load(args.name, args.home, args.directory, lex, hints)
    init = dict(load_ms=round((time.perf_counter() - start)*1000, 1),
                load_cpu_ms=round((time.process_time() - cpu)*1000, 1))
    print(init, flush=True)

    def measure(pcm):
        t0 = time.perf_counter()
        c0 = time.process_time()
        heard, stop = decode(pcm)
        raw = heard if args.name == 'qwen-live' else voice._formatted(heard, predict) if heard else ''
        default = review_text(lex, raw).default
        t1 = time.perf_counter()
        cpu_ms = (time.process_time() - c0) * 1000
        extras = {'acoustic_ms': round(decode.audio_ms, 3)} if hasattr(decode, 'audio_ms') else {}
        if args.name == 'qwen-live':
            extras.update(echo=bool(decode.last.alternative), confirm=decode.last.confirm)
        return dict(heard=heard, raw=raw, default=default, audio_ms=len(pcm)/32, **extras,
                    wall_ms=round((t1-t0)*1000, 3), cpu_ms=round(cpu_ms, 3),
                    end_ms=round((t1-(stop or t0))*1000, 3))

    if args.prepare:
        print(measure(sample), flush=True)
        return
    warmup = measure(sample)
    rows = []
    before = int(NPU_BUSY.read_text()) if NPU_BUSY.exists() else None
    decode_start = time.monotonic_ns()
    for prompt, pcm in data:
        result = measure(pcm)
        flags = score(prompt, result['raw'], result['default'])
        rows.append(dict(id=prompt['id'], group=prompt['group'], target=prompt['target'], **result, **flags))
        if len(rows) in (1, 2, 5) or len(rows) % 10 == 0:
            print(len(rows), 'clips, latest ms', result['wall_ms'], flush=True)
    decode_end = time.monotonic_ns()
    busy = (int(NPU_BUSY.read_text()) - before) if before is not None else None
    if args.name in NPU and busy is not None and busy <= 0:
        raise RuntimeError('No hardware NPU activity')
    stats = summary(rows)
    stats['npu_busy_us'] = busy
    stats['interval_ns'] = [decode_start, decode_end]
    print(args.name, stats, flush=True)
    report = dict(name=args.name, hints=hints, init=init, warmup=warmup, stats=stats, rows=rows)
    if args.validation:
        report['corpus'] = 'validation'
    with args.output.open('x') as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
        out.write('\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('name', choices=sorted(MODELS))
    parser.add_argument('--home', type=Path, default=Path.home() / '.local/share/gboard-local-voice')
    parser.add_argument('--readings', type=Path,
                        default=Path.home() / '.local/share/fcitx5/rime/cn_dicts/8105.dict.yaml')
    parser.add_argument('--short-demo', action='store_true', help='Use the first frozen short clip for startup')
    parser.add_argument('--validation', type=Path, help='Use additional 40 frozen clips instead of the original 80')
    parser.add_argument('--hints', action='store_true', help='Use the first 32 public technical hotwords')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', action='store_true', help='Compile and run an unscored demo')
    mode.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.name == 'qwen-live' and not args.hints:
        parser.error('qwen-live uses the installed public glossary, include --hints')
    if args.short_demo and not args.prepare:
        parser.error('--short-demo requires --prepare')
    if args.hints and args.name not in QWEN_TRIALS and args.name not in (
            'xasr', 'qwen', 'qwen-hybrid', 'qwen-reference', 'qwen-npu', 'qwen-demand'):
        parser.error('No optional prompt for this model')
    args.home = args.home.resolve()
    args.directory = args.directory.resolve()
    with tempfile.TemporaryDirectory(prefix='compare-asr-') as tmp:
        os.environ.update(HOME=tmp, XDG_RUNTIME_DIR=tmp, XDG_CACHE_HOME=tmp, XDG_DATA_HOME=tmp,
                          GBOARD_VOICE_RIME=tmp, GBOARD_VOICE_HOME=str(args.home),
                          GBOARD_VOICE_ENCODER='npu', OPENVINO_TELEMETRY_OPTOUT='1',
                          GBOARD_VOICE_TECH_INDEX=str(args.home / 'technical/index.json'),
                          OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
        run(args, Path(tmp))


if __name__ == '__main__':
    main()
