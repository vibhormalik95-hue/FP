"""Recompute the fixed-bank agreement reported in the paper."""
from collections import Counter
from json import loads
from math import sqrt
from pathlib import Path

receipt = loads(Path(__file__).with_name("receipt.json").read_text(encoding="utf-8"))
rows = receipt["outcomes"]
assert [r["case"] for r in rows] == list(range(1, 101))
fields = ("operation_match", "category_match", "strength_match")
assert all(type(row[k]) is bool for row in rows for k in fields)
counts = Counter(row["operation"] for row in rows)
assert counts == {"boost": 31, "mute": 31, "reset": 6, "clarify": 32}
n = len(rows)
correct = sum(all(row[k] for k in fields) for row in rows)
r, z = correct / n, 1.959963984540054
denom = 1 + z * z / n
center = (r + z * z / (2 * n)) / denom
radius = z * sqrt(r * (1 - r) / n + z * z / (4 * n * n)) / denom
interval = max(0, center - radius), min(1, center + radius)
print(f"{receipt['model']} ({receipt['effort']}): {correct}/{n}")
print(f"95% Wilson interval: {interval[0]:.1%} to {interval[1]:.1%}")
print(f"85% target met by lower bound: {interval[0] >= receipt['target']}")
