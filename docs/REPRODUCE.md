# Reproduce from a clean copy

Tested on Windows 11 with Python 3.12 and Node 22. The Windows commands are for Windows PowerShell 5.1 (they also
run in cmd.exe). Paid commands are marked **Paid model calls** before the command. Linux/macOS commands follow each Windows block; they were not run on Linux or macOS for
this submission. Nothing outside this folder is needed except the downloads below.

## Verify the paper or try the current app

- **Check the reported results:** run `python evidence/opus-comparison/recompute.py`
  from the main project folder. Check category shares with `python evidence/opus-comparison/category_shares.py` and the parser score with `python evidence/opus-parser/verify.py`.
- **Try the current app:** follow the [Windows quick start](TRY-THE-APP.md). It covers
  the manual route and both API-key options.

Run python evidence/opus-heldout/verify.py to recompute the separate ranking comparison from its saved case scores.

## 1. Install

```
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-tested.txt -e .
cd web
npm ci
cd ..
```

Linux/macOS: `python3.12 -m venv .venv && .venv/bin/python -m pip install --index-url https://download.pytorch.org/whl/cpu torch==2.5.1 && .venv/bin/python -m pip install -r requirements-tested.txt -e . && (cd web && npm ci)`
(the CPU index avoids the large CUDA build of torch). `requirements-lock.txt` lists every package of the tested
Windows environment, for an exact rebuild: `pip install -r requirements-lock.txt -e .` (on Linux add
`--extra-index-url https://download.pytorch.org/whl/cpu`; `colorama` in it is Windows-only and harmless elsewhere).

For the `anthropic` or `openai` providers also install their SDKs: `pip install -e .[providers]`. The `claude-cli`
provider needs the Claude Code CLI signed in on the computer; `ollama` needs a running Ollama.

## 2. Data

```
.\fetch-assets.cmd
```

Downloads three files from two GitHub releases of this repository (a zip with the processed KuaiRec cohort, the SASRec
checkpoints and the attribution; the English text layer and its label map) and checks every SHA-256.
See [NOTICE.md](../NOTICE.md) for the unresolved difference between the upstream licence declarations.
A file whose hash differs is reported and the command fails. Linux/macOS (or Git Bash): `./fetch-assets.sh`.

## 3. Checks

```
.\run-all-tests.cmd
```

Linux/macOS: `.venv/bin/python scripts/run_all_tests.py`. Runs the Python tests, the front-end tests, a fresh front-end
build (it must equal the committed `web/dist`), and
`scripts/verify_frozen.py`: every file under `study/` against `study/FROZEN-SHA256.txt` (the 4 redacted copies listed in
`study/REDACTIONS.json` against the public hash of their entry, which must name the frozen hash), the reported Experiment 1
means, and the fetched inputs against their published hashes. One test in `tests/test_controls.py` is skipped by
design: it needs the private parser development banks, which are not distributed.

## 4. Run

Follow the [quick start](TRY-THE-APP.md). Open one local server and use either the manual controls or **Model setup** on that page. A provider may charge for requests made with your key.

On Linux or macOS, after installing the dependencies and fetching the assets, start the same app with `.venv/bin/python scripts/run_app.py` and open http://127.0.0.1:8995/. The development and benchmark commands below are separate from normal use.

## 5. Frozen study

* `study/e1/combined-summary.json`: Experiment 1, frozen in October 2026 (SHA-256 6c282d68...). Its rule arm reruns
  from the fetched data and checkpoints with:

  ```
  .venv\Scripts\python.exe scripts\run_pipeline.py --backend rule --skip-tests --skip-data --skip-train --skip-parser --skip-explanations --output runs\e1-rule
  ```

  Linux/macOS: `.venv/bin/python scripts/run_pipeline.py --backend rule --skip-tests --skip-data --skip-train --skip-parser --skip-explanations --output runs/e1-rule`.

  (`scripts/evaluate_matrix.py` for every seed, then its combined summary). Every metric of
  `runs\e1-rule\evaluation\combined-summary.json` equals the frozen file (317 of 318 numeric fields; the other is
  `wall_seconds`, the run time). Steps that need non-distributed inputs: `--skip-parser`
  is required because the parser banks (`data/parser_test.jsonl`) are private, and the Llama arm needs Ollama with
  llama3.1:8b and the frozen parse cache. `scripts/fetch_data.py` and `scripts/train.py` rebuild the data and checkpoints
  from the KuaiRec download (not needed to rerun the metrics).
* `study/e2/`, `study/protocols/`: Experiment 2 protocol, rubric and evidence. The code that built its references is
  not part of this submission (it is available from the author on request).
* `study/e3/`: the frozen Experiment 3 evaluation set and its measured runs. The workflows they measured belong to the
  earlier version of the app (available from the author on request); this app is a new implementation and is not the
  measured system.
* The frozen files are kept byte for byte, except four redacted copies: the supervisor's name, the local account and
  computer names and two home-directory paths were replaced by placeholders (`study/REDACTIONS.json` lists each
  substitution, the original and public hashes). The originals are kept privately by the author. Other frozen files
  still name the author (as labeller, reviewer or owner), the author's GitHub login, and AI agents whose working names
  are first names; they hold no secret.

## 6. Manual vs model comparison

The [paper comparison receipt](../evidence/opus-comparison/README.md) recomputes the six-task results
offline. The command below runs a different comparison suite on the current app; it does not recreate
the paper's 24 runs.

**Paid model calls** (one or more per task). `--max-calls 30` stops the script before call 31 (30 is also the
default for a paid provider) and keeps the results written so far; `--only T01` runs one task:

```
.venv\Scripts\python.exe scripts\compare_manual_llm.py --provider claude-cli --model claude-opus-5-5 --effort medium --max-calls 30 --only T01
```

Without `--only` it runs every task and the memory part, as far as the cap allows. Writes
`evidence/manual-vs-llm/<run>/` (tasks, drafts, metrics, steps and corrections). The app shows the saved six-task paper comparison separately.

For browser checks, see [Tests in the app guide](TRY-THE-APP.md#tests).
