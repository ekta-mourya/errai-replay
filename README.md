# Errai Replay

[![tests](https://github.com/ekta-mourya/errai-replay/actions/workflows/tests.yml/badge.svg)](https://github.com/ekta-mourya/errai-replay/actions/workflows/tests.yml)
**Live demo:** https://ekta-mourya.github.io/errai-replay/

**Given a red build, which function and which line most likely broke?**
Errai Replay answers from two inputs, which tests failed and which lines each
test executed, and then checks its answer against the fix the original
engineers wrote.

It is evaluated on [opendbc](https://github.com/commaai/opendbc), the
open-source, MISRA C:2012-checked safety code that decides which CAN messages
a driver-assistance computer may send to a car. Every historical case links to
the real fix on GitHub, so each result can be checked at its source.

<!-- headline:start -->
| | Real defects (history) | Bug types never used while building |
|---|---|---|
| Right function ranked 1st | **11/17** | **28/46** |
| Right function in top 3 | **15/17** | **43/46** |
| Baseline: file from test name, functions at random (top 3) | 63% | 28% |
| Right file in top 3 / guessed from test name | 16/17 / 16/17 | 46/46 / 27/46 |
| Median time to rank, after a ~31 s traced test run | 0.82 s | 0.122 s |

All sets, baselines and the cases no test caught: [docs/RESULTS.md](docs/RESULTS.md).
<!-- headline:end -->

## What goes in, what comes out

| | |
|---|---|
| **Input** | A C code base with a test suite that can run one test at a time; a build you can add a compiler flag to; for evaluation, its git history |
| **Per failing build, Errai outputs** | Ranked suspect functions, each with its most suspicious line, a score, how many failing and passing tests ran that line, and a confidence for the whole ranking. Also: the recent commits that edited those functions |
| **Per evaluation run** | `results/summary.json` (all metrics and baselines), one JSON record per case, a generated [results report](docs/RESULTS.md) and a clickable [demo page](demo/index.html) |

Example ranking for one real defect (`opendbc` commit `af6b8cbd`, *Ford: fix
blocked steering msgs*), before the fix is read:

```
#  function                      where             score  failing  passing
1  steer_curvature_cmd_checks    lateral.h:276     0.45   3/3      12
2  ford_rx_hook                  ford.h:116        0.38   3/3      18
3  ford_compute_checksum         ford.h:57         0.35   3/3      21
4  ford_get_checksum             ford.h:42         0.35   3/3      21
confidence 0.30 · real fix changed: steer_curvature_cmd_checks, ford_rx_hook
```

The demo page shows every case like this, with an "unseal the fix" step.

## How it works

1. **Recreate the bug.** Take a commit that changed safety code and its tests;
   put the old safety source back, keep the new tests. Or inject one small
   change into today's code.
2. **Run and observe.** Compile opendbc's own test harness with
   `-fsanitize-coverage=trace-pc` and a small hook, run the unmodified suite
   (~4,000 tests), and record which basic blocks each test executed.
3. **Rank, blind.** Score every line with Ochiai: lines run by the failing
   tests and rarely by passing ones rank highest. A function scores as its
   best line.
4. **Unseal and score.** Read what the fix changed, find where it landed in
   the ranking (ties count against Errai), and compare with baselines.

No machine-learning model, no network and no GPU. Every score can be
explained from two counts.

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (components, data flow,
diagrams, design decisions) and [docs/METHODOLOGY.md](docs/METHODOLOGY.md)
(data sets, answer key, metrics, baselines, threats to validity).

## Run it

Linux x86-64, Python 3.11+, gcc, binutils, git. About an hour on two cores for
the full historical replay; the unit tests take a couple of seconds.

```bash
git clone https://github.com/commaai/opendbc.git
pip install -r requirements.txt

# unit tests for this repository
python -m pytest tests

# 1. which commits to replay
python -m errai_replay.mine_candidates --repository opendbc --output data/candidates_all.json
# 2. historical replay (fixed and buggy tree, full traced suite on each)
python -m errai_replay.replay --repository opendbc --candidates data/candidates_all.json --output runs
# 3. injected bugs; operator was seen while building, constant and arithmetic were not
python -m errai_replay.inject_bugs --repository opendbc --family operator   --count 40 --seed 2026 --output runs_injected
python -m errai_replay.inject_bugs --repository opendbc --family constant   --count 25 --seed 4242 --output runs_unseen_constant
python -m errai_replay.inject_bugs --repository opendbc --family arithmetic --count 25 --seed 4242 --output runs_unseen_arithmetic
# 4. score everything
python -m errai_replay.evaluate --repository opendbc --runs runs --labels data/labels.json --output results \
  --injected-runs injected=runs_injected unseen_constant=runs_unseen_constant unseen_arithmetic=runs_unseen_arithmetic
# 5. report and demo page
python -m errai_replay.build_demo --results results --output demo --repository opendbc
python -m errai_replay.report --results results --run demo/run.json --output docs/RESULTS.md --readme README.md
```

Open `demo/index.html` through any static file server
(`python -m http.server -d demo`).

## How to evaluate it in 30 minutes

1. Read [docs/RESULTS.md](docs/RESULTS.md) and pick three cases from
   `results/bugs.json`, including one Errai missed.
2. For each, open the fix on GitHub (`https://github.com/commaai/opendbc/commit/<sha>`)
   and check that the answer key in the record matches it.
3. Run `python -m pytest tests`; read `tests/test_localize.py` for the
   ranking maths checked against hand-worked examples.
4. Change a label in `data/labels.json` or the confidence threshold, rerun
   `evaluate.py`, and see how the numbers move.
5. Read section 7 of [METHODOLOGY.md](docs/METHODOLOGY.md): what this does not show.

## Repository layout

```
errai_replay/
  mine_candidates.py   which commits to replay
  replay.py            build fixed and buggy trees, run the traced suite on both
  inject_bugs.py       one small change in today's code (operator, constant, arithmetic)
  traced_build.py      compile opendbc's harness with basic-block tracing; block -> line
  trace/errai_trace.c  the tracing hook
  suite_runner.py      run the unmodified test suite, record per-test coverage
  localize.py          Ochiai ranking by line or by function, confidence
  rank_commits.py      rank recent commits by the suspicious code they edited
  ground_truth.py      what the real fix changed (read only after ranking)
  evaluate.py          score every case, baselines, summaries
  report.py            write docs/RESULTS.md from the result files
  build_demo.py        copy results next to the demo page
  c_functions.py       C function line ranges (tree-sitter)
  git_history.py       the git commands used above
data/                  candidate lists and hand labels
results/               scored results (raw per-test runs are not committed; ~2 MB per case)
demo/                  static demo page and its data
docs/                  architecture, methodology, results
tests/                 unit tests: maths, parsing, git blame, the tracer, the injector
```

## Using it on another code base

Three adapters are specific to opendbc, each in one place: which files are
product code (`git_history.is_safety_source_file`), how the harness compiles
(`traced_build.build_traced_library`) and how tests run
(`suite_runner.py`). See section 7 of [ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Licence

Apache 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). opendbc is © comma.ai,
MIT licence; it is cloned at run time, not included.
