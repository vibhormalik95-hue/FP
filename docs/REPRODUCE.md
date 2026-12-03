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

Linux/macOS: `.venv/bin/python scripts/run_all_tests.py`. Runs the Python tests, the front-end tests, a fresh front-end build, and SHA-256 checks for the frozen Experiment 1 summary and fetched inputs. One test in `tests/test_controls.py` is skipped by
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

## Build the paper

In the paper/source directory, run pdflatex COMP9500-Paper.tex twice with IEEEtran installed.
