"""Checks use synthetic counters and never require elevated permissions."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from asr_energy import Trace, calculate


class EnergyTest(unittest.TestCase):
    def test_wrap_interpolation(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / 'energy.tsv'
            f.write_text('0 900000 500000 900000\n500000000 150000 750000 150000\n')
            t = Trace(f, 1000000)
            for watts in t.interval(100000000, 400000000):
                self.assertAlmostEqual(watts, .5)
            with self.assertRaises(ValueError):
                t.at(600000000)

    def test_background_and_minutes(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            ns = 10**9
            times = [('model', 'begin', 12*ns), ('model', 'end', 24*ns)]
            (p / 'events.jsonl').write_text(''.join(json.dumps(v)+'\n' for v in times))
            sample = {'interval_ns': [13*ns, 23*ns], 'audio_s': 60, 'rtf': 1/6}
            (p / 'model.json').write_text(json.dumps(dict(stats=sample)))
            # 3 W background, 9 W during ten seconds of recognition.
            with (p / 'energy.tsv').open('w') as f:
                for sec in range(36):
                    joules = 3*sec + 6*min(10, max(0, sec-13))
                    print(ns*sec, joules*10**6, 0, 0, file=f)
            r = calculate(p, 200000000, 60)['model']
            self.assertEqual(r['package_w'], 9)
            self.assertEqual(r['extra_j'], 60)
            self.assertAlmostEqual(r['extra_wh_per_10min'], 1/6, places=5)
            self.assertAlmostEqual(r['battery_pct_10min'], 100/360, places=5)
