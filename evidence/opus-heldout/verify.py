"""Recompute held-out Opus results from the saved case scores."""
import json
import math
import random
from pathlib import Path

root = Path(__file__).resolve().parent
receipt = json.loads((root / 'receipt.json').read_text(encoding='utf-8'))
expected = json.loads((root / 'summary.json').read_text(encoding='utf-8'))
cases = list(receipt['cases'].values())
ranks = list(receipt['rankings'].values())

def fraction(group, field):
    values = [row[field] for row in cases if row['group'] == group]
    return f'{sum(values)}/{len(values)}'

def mean(values):
    values = list(values)
    return sum(values) / len(values)

def average(side, field, actions=None):
    return mean(row[side][field] for row in ranks if actions is None or row['action'] in actions)

hr_diffs = [row['opus']['hr1'] - row['baseline']['hr1'] for row in ranks]
rng = random.Random(2026)
boot = sorted(mean(rng.choice(hr_diffs) for _ in hr_diffs) for _ in range(5000))
lower = round(boot[125], 4)
margin = -0.10 * average('baseline', 'hr1')
actual = {
    'cases': len(cases), 'ranking_cases': len(ranks), 'users': receipt['users'],
    'exact_indirect': fraction('NL', 'exact'), 'abstention': fraction('AB', 'abstained'),
    **{k: mean(r[k] for r in cases if r['group'] == 'NC')
       for k in ('member_f1', 'member_precision', 'member_recall')},
    'tcp10': average('opus', 'target_share', {'boost', 'only'}),
    'tcer10': average('opus', 'target_share', {'hide', 'reduce'}),
    'hr1': average('opus', 'hr1'), 'ndcg10': average('opus', 'ndcg10'),
    'hr1_difference': mean(hr_diffs), 'hr1_ci_lower': lower,
    'hr1_relative_margin': margin, 'hr1_relative_noninferiority': lower > margin,
    'hr1_absolute_noninferiority': lower > -0.10,
    'ndcg10_difference': mean(row['opus']['ndcg10'] - row['baseline']['ndcg10'] for row in ranks),
}
for key, value in actual.items():
    other = expected[key]
    if not (math.isclose(value, other, abs_tol=1e-12) if isinstance(value, float) else value == other):
        raise SystemExit(f'{key}: {value!r} != saved {other!r}')
print(json.dumps(actual, indent=2))
