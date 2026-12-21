"""Cold process costs, alternating the order of models between repeats."""
import argparse
import ast
import json
from pathlib import Path
import resource
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('names', nargs='+')
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    driver = Path(__file__).with_name('compare_asr.py')
    runs = []
    for index in range(args.repeats):
        for short in (True, False):
            for name in args.names[::1 if (index + short) % 2 else -1]:
                cmd = [sys.executable, '-sB', str(driver), str(args.directory), name, '--hints', '--prepare']
                if short:
                    cmd.append('--short-demo')
                before = resource.getrusage(resource.RUSAGE_CHILDREN)
                start = time.monotonic()
                output = subprocess.check_output(cmd, text=True)
                elapsed = time.monotonic() - start
                after = resource.getrusage(resource.RUSAGE_CHILDREN)
                cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
                init, first = [ast.literal_eval(line) for line in output.splitlines() if line.startswith('{')]
                row = dict(name=name, short=short, **init, audio_ms=first['audio_ms'],
                           first_ms=first['wall_ms'], first_cpu_ms=first['cpu_ms'],
                           total_ms=round(elapsed * 1000, 2), cpu_ms=round(cpu * 1000, 2))
                runs.append(row)
                print(row, flush=True)
    with args.output.open('x') as out:
        json.dump(runs, out, indent=2)
        out.write('\n')


if __name__ == '__main__':
    main()
