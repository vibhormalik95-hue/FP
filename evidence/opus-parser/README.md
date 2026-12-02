# Fixed-bank parser evaluation

Run `python evidence/opus-parser/verify.py` from the repository root to recompute the parser score and confidence interval. The receipt records a match or mismatch for each field and request. It excludes private prompts, labels, full provider responses and logs.

The evaluation used a fixed bank of 100 synthetic requests. It checks agreement against the fixed rubric, not performance on unseen requests, ranking quality, or the six-task manual comparison. The public receipt verifies the arithmetic; recreating the per-field matches requires the original bank and responses.
