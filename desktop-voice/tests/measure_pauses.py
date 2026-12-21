"""Exercise the silence gate with the frozen corpus, without opening a device."""
import argparse
from pathlib import Path
import json
import time
from qwen_session import split_pauses, transcribe, FRAME, windows
from compare_asr import NPU_BUSY, corpus, load


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--trim', action='store_true', help='Test the experimental pause trimmer')
    args = parser.parse_args()
    splitter = split_pauses if args.trim else windows
    home = Path.home() / '.local/share/gboard-local-voice'
    base = json.loads(args.baseline.read_text())
    data = corpus(args.directory, home)
    loads = 0
    calls = []

    def factory():
        nonlocal loads
        loads += 1
        decode, _ = load(base['name'], home, args.directory, None, base['hints'])

        def logged(pcm):
            calls.append(len(pcm))
            return decode(pcm)
        return logged

    def timed(chunks, splitter):
        before = int(NPU_BUSY.read_text())
        start, cpu = time.monotonic(), time.process_time()
        heard = transcribe(chunks, factory, splitter=splitter)
        return dict(wall_ms=round(1000 * (time.monotonic() - start), 2),
                    cpu_ms=round(1000 * (time.process_time() - cpu), 2),
                    busy_us=int(NPU_BUSY.read_text()) - before, heard=heard)

    silence = bytes(3200)
    blank = timed([silence] * 600, splitter)
    assert not loads and not blank['heard']
    same_pcm = sum(list(splitter([pcm])) == [pcm] for _, pcm in data)
    assert same_pcm == len(data)
    # Trimming experiment: append pauses to the continuous 20 ms stream.
    # Safe control: pass the original segments and whole 6 s silence windows.
    def chunks():
        for _, pcm in data:
            if args.trim:
                yield pcm + bytes(-len(pcm) % FRAME)
                yield from [silence] * 120
            else:
                yield pcm
                yield bytes(12 * 32000)

    def presegmented(stream, seconds):
        for chunk in stream:
            yield from windows([chunk], seconds)

    trial = timed(chunks(), split_pauses if args.trim else presegmented)
    assert loads == 1 and len(calls) == len(data)
    changes = []
    from compare_asr import score
    raw_hits = 0
    for row, text, (prompt, _) in zip(base['rows'], trial['heard'], data, strict=True):
        if row['heard'] != text:
            changes.append(row['id'])
        raw_hits += score(prompt, text, text)['raw_hit']
    report = dict(trim=args.trim, name=base['name'], unmodified_clips=same_pcm, silence_60s=blank,
                  calls=len(calls), loads=loads, pause_s=12, input_s=sum(len(c) for c in chunks())/32000,
                  decoded_s=sum(calls)/32000, changes=changes, heard_hits=raw_hits, session=trial)
    print({key: val for key, val in report.items() if key != 'session'})
    with args.output.open('x') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
        f.write('\n')


if __name__ == '__main__':
    main()
