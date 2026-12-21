"""Check per-clip reports and compute supplementary Simplified Chinese metrics.

Run in the synthesis environment with opencc-python-reimplemented==0.1.7.
This does not change any recognizer output or the original term scoring.
"""
from collections import Counter
import json
from pathlib import Path
import sys

from opencc import OpenCC

from benchmark_terms import contains
from compare_asr import HERE, score, summary
from synthesize_terms import cases


def verify(path, convert):
    data = json.loads(path.read_text())
    rows = data['rows']
    stats = data['stats']
    if not summary(rows).items() <= stats.items():
        raise ValueError(f'Inconsistent summary in {path}')
    reference = json.loads((HERE / 'technical-results.json').read_text())['samples']
    prompts = list(cases())
    if data.get('corpus') == 'validation':
        from qwen_validation import cases as held_out
        prompts = list(held_out())
        reference = prompts
    extra = Counter()
    terms = {p['target'] for p in prompts if p['group'] == 'tech'}
    for row, prompt, old in zip(rows, prompts, reference, strict=True):
        if any(row[k] != prompt[k] for k in ('id', 'group', 'target')):
            raise ValueError(f"Unexpected prompt {row['id']}")
        text = row['default']
        if not score(prompt, row['raw'], text).items() <= row.items():
            raise ValueError(f"Score mismatch {row['id']}")
        if data['name'] == 'zipformer' and old['technical'][:2] != [row['raw'], text]:
            raise ValueError(f"Baseline changed {row['id']}")
        simplified = convert(text)
        flags = score(prompt, row['raw'], simplified)
        extra['all_t2s'] += flags['hit']
        extra['exact_t2s'] += flags.get('mixed_exact', False)
        extra['intrusions'] += row['group'] != 'tech' and any(contains(text, t) for t in terms)
        if row['group'] == 'tech':
            extra[row['target']] += row['hit']
    print(path.stem, 'tech/mixed/ordinary/near/total', *(stats[g]['hit'] for g in
          ('tech', 'mixed', 'control', 'negative', 'all')), 'exact', stats['mixed']['exact'],
          't2s total/exact', extra['all_t2s'], extra['exact_t2s'], 'false positives', extra['intrusions'],
          'I2C/SPI/semantic analyzer', *(extra[t] for t in ('I2C', 'SPI', 'semantic analyzer')))


if __name__ == '__main__':
    converter = OpenCC('t2s')
    for file in sys.argv[1:]:
        verify(Path(file), converter.convert)
