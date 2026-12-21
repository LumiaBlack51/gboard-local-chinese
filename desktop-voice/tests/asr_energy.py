"""Score energy from a read-only Linux RAPL trace and compare_asr intervals.

energy.tsv columns, separated by whitespace: monotonic_ns, package_uj, core_uj, dram_uj.
events.jsonl contains [run_label, begin_or_end, monotonic_ns]. See the report
for the sampling interval, machine, range and limitations of this comparison.
"""
import argparse
from bisect import bisect_left
import json
from pathlib import Path


class Trace:
    def __init__(self, path, wrap):
        self.time, self.joules = [], []
        prev = None
        total = [0., 0., 0.]
        for line in path.read_text().splitlines():
            stamp, *raw = map(int, line.split())
            if len(raw) != 3 or self.time and stamp <= self.time[-1]:
                raise ValueError('Invalid energy sample')
            if prev is not None:
                for i, value in enumerate(raw):
                    total[i] += ((value - prev[i]) % wrap) / 1e6
            self.time.append(stamp)
            self.joules.append(tuple(total))
            prev = raw

    def at(self, ns):
        i = bisect_left(self.time, ns)
        if i == len(self.time) or ns < self.time[0]:
            raise ValueError('Missing energy measurements')
        if self.time[i] == ns:
            return self.joules[i]
        dt = self.time[i] - self.time[i-1]
        if dt > 1e9:
            raise ValueError('Energy sampling gap over 1 second')
        t = (ns - self.time[i-1]) / dt
        return tuple(a + (b-a)*t for a, b in zip(self.joules[i-1], self.joules[i]))

    def interval(self, begin, end):
        if end <= begin:
            raise ValueError('Invalid interval')
        return [(b-a)*1e9/(end-begin) for a, b in zip(self.at(begin), self.at(end))]


def calculate(directory, wrap, capacity):
    trace = Trace(directory / 'energy.tsv', wrap)
    events = {}
    for row in (directory / 'events.jsonl').read_text().splitlines():
        label, stage, ns = json.loads(row)
        events.setdefault(label, {})[stage] = ns

    def energy(first, last, begin, end):
        # Independent background windows. Skip the two seconds nearest the run.
        before = trace.interval(first-10_000_000_000, first-2_000_000_000)[0]
        after = trace.interval(last+2_000_000_000, last+10_000_000_000)[0]
        pkg, core, dram = trace.interval(begin, end)
        secs = (end-begin)/1e9
        net = (pkg - (before+after)/2)*secs
        return dict(before_w=before, after_w=after, package_w=pkg, cores_w=core, dram_w=dram,
                    seconds=secs, package_j=pkg*secs, extra_j=net)

    results = {}
    for label, event in events.items():
        if 'end' not in event or event['end'] + 10_000_000_000 > trace.time[-1]:
            continue
        if '-cold' in label:
            if not label.endswith('-cold2'):
                continue
            base = label.rsplit('-cold', 1)[0]
            start = events[base + '-cold0']['begin']
            stop = event['end']
            result = energy(start, stop, start, stop)
            result['extra_j_per_launch'] = result['extra_j']/3
            result['battery_pct_100_launches'] = result['extra_j_per_launch']*100/3600/capacity*100
        else:
            report = json.loads((directory / (label+'.json')).read_text())
            stats = report['stats']
            begin, end = stats['interval_ns']
            result = energy(event['begin'], event['end'], begin, end)
            result['extra_wh_per_10min'] = result['extra_j'] * 600 / stats['audio_s'] / 3600
            result['battery_pct_10min'] = result['extra_wh_per_10min'] / capacity * 100
            result['rtf'] = stats['rtf']
        results[label.removesuffix('2') if '-cold' in label else label] = {
            k: round(v, 5) for k, v in result.items()}
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--range-uj', type=int, default=262143328850)
    parser.add_argument('--capacity-wh', type=float, default=64.52)
    args = parser.parse_args()
    print(json.dumps(calculate(args.directory, args.range_uj, args.capacity_wh), indent=2))
