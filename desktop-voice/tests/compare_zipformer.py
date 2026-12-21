#!/usr/bin/env python3
"""Compare transcripts and process CPU using public or generated mono test WAVs."""
import argparse
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from worker import recognize as voice
from npu import worker_env


def measure(engine, stream, samples):
    import numpy as np
    wall, cpu = time.monotonic(), time.process_time()
    partials = []
    for chunk in samples:
        stream.accept_waveform(voice.RATE, chunk)
        while engine.is_ready(stream):
            engine.decode_stream(stream)
            partials.append(engine.get_result(stream))
    tail = time.monotonic()
    stream.accept_waveform(voice.RATE, np.zeros(voice.RATE // 2, dtype=np.float32))
    stream.input_finished()
    while engine.is_ready(stream):
        engine.decode_stream(stream)
    result = engine.get_result(stream)
    finish = time.monotonic()
    return {'text': result, 'partial_count': len(partials),
            'cpu_ms': round(1000 * (time.process_time() - cpu), 2),
            'elapsed_ms': round(1000 * (finish - wall), 2),
            'tail_ms': round(1000 * (finish - tail), 2)}


def bench(folder, model, cache, hotwords, threads):
    import numpy as np
    import sherpa_onnx as sh
    from zipformer import stream
    from zipformer.encoder import Encoder
    paths = sorted(folder.glob("*.wav"))
    if not paths:
        raise ValueError("No test WAV files")
    data = {p.stem: [np.frombuffer(a, '<i2').astype('float32') / 32768 for a in voice._wav(p)]
            for p in paths}
    if model:
        enc = Encoder(model, cache_dir=cache)
    else:
        from zipformer.encoder import load_prepared
        enc = load_prepared(cache)
    words = ('第一种', '第二种', '星期三', '时间', '英文') if hotwords else ()
    orig = sh.OnlineRecognizer.from_transducer
    try:
        sh.OnlineRecognizer.from_transducer = lambda **kw: orig(**{**kw, 'num_threads': threads})
        cpu, source = voice._recognizer(sh, words)
    finally:
        sh.OnlineRecognizer.from_transducer = orig
    for key, samples in data.items():
        if source is None:
            source = cpu.create_stream(hotwords=voice._phrases(words))
        ref = measure(cpu, source, samples)
        source = None
        alt = measure(*stream.create(voice.MODELS, enc, hotwords=words), samples)
        yield {'clip':key, 'hotwords': hotwords, 'asr_match':ref['text'] == alt['text'],
               'reference':ref, 'npu':alt}


def main():
    import os
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder', type=Path, help='Only non-private mono 16 kHz test audio')
    p.add_argument('--model', type=Path, help='Explicit graph for initial compile; omit for prepared blob')
    p.add_argument('--cache', type=Path, required=True)
    p.add_argument('--hotwords', action='store_true')
    p.add_argument('--threads', type=int, default=1)
    args = p.parse_args()
    if os.environ.get('LD_LIBRARY_PATH') != worker_env().get('LD_LIBRARY_PATH'):
        os.execve(sys.executable, [sys.executable,'-B',__file__,*sys.argv[1:]], worker_env())
    for row in bench(args.folder, args.model, args.cache, args.hotwords, args.threads):
        print(json.dumps(row,ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
