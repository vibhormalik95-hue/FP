# Manual controls and natural language: six-task receipt

The comparison used build `86cb38d56951532b688ea03d395c8833448fc742`, with the same starting
feed and deterministic ranker for both routes. Each route attempted each task twice. `L` is the
natural-language route (Claude Opus 5.5, medium effort); `M` is the manual route. The released
app is a later snapshot; these are results from the measured build, not a rerun of the release.

Run `python evidence/opus-comparison/recompute.py` from the repository root to score the
24 published, reduced rows and recalculate the aggregates. It needs only Python, with no
API, assets or model calls. It gives 12/12 final outcomes for both routes under the final
scoring rule. Language required fewer median actions on 6/6 tasks with searches included,
5/6 with searches excluded, 3/6 counting only instructions, and 3/6 counting state changes.

- D01-D04 use the two recorded outcome ratings: mean fulfilment of 2, and mean unwanted
  changes of at most 0.5.
- D05 requires all 71 items in the target category to be removed, the requested item at
  rank one, and the retained starting top-ten items in order. D06 requires all 112 items
  in the target category to be removed, including all 59 basketball items. For these two
  tasks the final scoring rule also accepts the specified task-relevant tags outside the
  named categories. Other removals fail the rule. This rule was applied to saved outcomes;
  it did not change or rerun the feeds.
- The primary counts include submissions, approvals and manual searches. Each route has a
  separate count for instructions, and one for state changes. The two run-window totals
  are elapsed time rather than active human effort. Provider latency and total time spent
  in proposal requests are reported separately.

The receipt retains counts, test outcomes, execution times, and SHA-256s of the source
files. It omits feed records, private paths, judges' notes, raw action logs and model
transcripts. It reproduces the scoring and manuscript aggregates from the reduced
evidence, not the original task execution or the data-to-count extraction by itself.
With authorized access to the original `19 Delegation` directory, pass it as the script's
sole argument to check the source hashes and regenerate the receipt in memory.


## Category share in the six tasks

Run the following from the repository root:

    python evidence/opus-comparison/category_shares.py

The receipt stores one bit per rank for each target, not item IDs or titles. The script counts
matches in the first 10 and 20 positions and averages the two runs for each interface. Divide by
the number of positions to obtain the share. TCP is the share for requested categories; TCER is
residual exposure for reduced or excluded categories. Retention is reported separately.
These are descriptive measurements added after the benchmark, not new trials or a new pass rule.

With authorized access to the original run directory, pass it as the sole argument to also verify
the input hashes and reconstruct every membership bit. The old five-condition, parser, and
held-out relevance measurements remain separate under study/. They are not measurements of Opus
on the six tasks.