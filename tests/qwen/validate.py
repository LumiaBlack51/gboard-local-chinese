"""Run the 40 frozen synthetic cases on the test APK, or rescore a saved log."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys
import wave

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / 'artifacts/qwen'
CORPUS = ROOT / 'desktop-voice/tests/asr80/compact/validation/manifest.jsonl'
PACKAGE = 'local.gboard.asrtest'
sys.path.insert(0, str(ROOT / 'desktop-voice/tests'))
from compare_asr import score


def samples(folder, cases):
    for name, row in cases.items():
        path = folder / row['wav']
        if hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256']:
            raise ValueError(f'Changed synthetic clip: {name}')
        with wave.open(str(path)) as clip:
            if (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) != (16000, 1, 2):
                raise ValueError(f'Expected mono PCM16 at 16 kHz: {name}')
            if not 0 < clip.getnframes() <= 96000:
                raise ValueError(f'Invalid clip length: {name}')
            yield name + '.pcm', clip.readframes(clip.getnframes())


def run(serial, folder, cases):
    adb = ['adb', '-s', serial, 'shell', '-T']

    def send(name, data):
        if not re.fullmatch(r'[a-zA-Z0-9-]+\.(pcm|onnx|bin)', name):
            raise ValueError(name)
        subprocess.run([*adb, 'run-as', PACKAGE, "sh -c 'cat > files/" + name + "'"],
                       input=data, check=True)

    for name in ('vocab.bin', 'embedding.bin', 'spectrum.onnx'):
        send(name, (WORK / 'models' / name).read_bytes())
    for name, data in samples(folder, cases):
        send(name, data)
    return subprocess.check_output([*adb, 'am', 'instrument', '-w', '-e', 'graph', 'speech',
                                    '-e', 'cases', ','.join(cases),
                                    PACKAGE + '/local.gboard.voice.AsrTest'], text=True)


def report(log, cases):
    records = []
    for chunk in log.split('INSTRUMENTATION_STATUS_CODE:'):
        row = dict(re.findall(r'INSTRUMENTATION_STATUS: (\w+)=(.*)', chunk))
        if 'case' not in row:
            continue
        row['ms'] = int(row['ms'])
        row.update(score(cases[row['case']], row['text'], row['text']))
        records.append(row)
    if ('INSTRUMENTATION_CODE: -1' not in log or len(records) != len(cases)
            or {r['case'] for r in records} != set(cases)):
        raise ValueError('Incomplete instrumentation output')
    times = sorted(r['ms'] for r in records)
    return dict(corpus=str(CORPUS.relative_to(ROOT)),
                load_ms=int(re.search(r'loadMs=(\d+)', log)[1]),
                warm_median_ms=statistics.median(times), warm_p95_ms=times[37],
                hits=sum(r['hit'] for r in records),
                mixed_hits=sum(r['hit'] for r in records if 'mixed_exact' in r),
                mixed_exact=sum(r.get('mixed_exact', False) for r in records),
                samples=records)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--serial')
    mode.add_argument('--log', type=Path)
    parser.add_argument('--clips', type=Path,
                        default=Path.home() / '.cache/gboard-voice-bench/tech80/validation')
    args = parser.parse_args()
    cases = {r['id']: r for r in map(json.loads, CORPUS.read_text().splitlines())}
    if len(cases) != 40:
        parser.error('Expected the 40-case validation manifest')
    if args.log:
        log = args.log.read_text()
    else:
        log = run(args.serial, args.clips, cases)
        (WORK / 'validation.log').write_text(log)
    print(json.dumps(report(log, cases), ensure_ascii=False, indent=2))
