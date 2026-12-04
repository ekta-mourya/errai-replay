# errai-replay

Blind replay of real automotive safety bugs. For each bug, Errai sees only what
CI saw (which tests failed and which C functions every test executed) and ranks
the suspect files and functions. The real fix is read only afterwards, to score
the ranking.

The code under test is [opendbc](https://github.com/commaai/opendbc): open-source
C (MIT licence) that decides which CAN messages a driver-assistance computer may
send to a car. It is checked against MISRA C:2012, has 100% line coverage on its
safety tests, and runs on hardware in the loop. It is the closest public stand-in
for Tier-1 ECU safety code; it is **not** AUTOSAR Classic production code.

## Results (4 Dec 2026, opendbc master)

| | Real defects (17) | Injected bugs (35) |
|---|---|---|
| Right function ranked 1st | 11/17 | 30/35 |
| Right function in top 3 | 15/17 | 32/35 |
| Same, ranking whole functions instead of lines (1st / top 3) | 7/17 / 13/17 | 18/35 / 28/35 |
| Baseline: file from test name, functions at random (top 3, expected) | 63% | 45% |
| Right file in top 3 | 16/17 | 35/35 |
| Baseline: file guessed from test name | 16/17 | 29/35 |
| Top-ranked line within 3 lines of the fix | 5/17 | 22/35 |
| Median time to rank, after the traced test run (~31 s) | 0.8 s | 0.1 s |

* 88 historical commits replayed; 33 reproduced (17 defects or missing safety
  checks, 16 intended changes, scored separately); 49 changed no test outcome;
  6 could not be built in isolation (`results/replay_status.json`).
* 40 injected bugs: 35 caught by at least one test and scored, 2 caught by no
  test (gaps in the suite, listed in `results/summary.json`), 3 did not compile
  or crashed the test process.
* Commit ranking (experimental): the introducing commit is in Errai's top 3 for
  3/10 defects with a blame answer, against 0/10 when ranking by recency alone.

Full records: `results/summary.json`, `results/bugs.json`, `results/injected.json`;
the clickable version is `demo/index.html`.

## How a case is built

1. `mine_candidates.py` lists commits that changed safety C source **and** a
   safety test, modifying existing files only.
2. `replay.py` builds two trees for each candidate:
   - *fixed*: the commit as it is;
   - *buggy*: the same commit with each changed safety source file put back to
     its parent version. The commit's tests stay, so a test added with the fix
     can expose the bug (the Defects4J recipe).

   Both trees run the **full** safety suite (about 4,000 tests) with tracing on.
   A case is reproduced when some test passes on *fixed* and fails on *buggy*.
3. `evaluate.py` asks Errai for a ranking using only the buggy run, then reads
   the real fix and scores the ranking.

## How Errai ranks

`traced_build.py` compiles opendbc's own test harness with
`-fsanitize-coverage=trace-pc` and links `trace/errai_trace.c`, a short hook that
records which basic blocks ran. `suite_runner.py` points the unmodified test
suite at that library and stores, per test, its outcome and the blocks it ran;
`addr2line` turns blocks into file, line and function.

`localize.py` scores each line with Ochiai, a standard spectrum-based fault
localisation measure, and a function scores as its most suspicious line:

```
failed_and_ran / sqrt(total_failing_tests * (failed_and_ran + passed_and_ran))
```

Code that the failing tests ran, and the passing tests mostly did not, ranks
highest. The same data is also ranked by whole function and both are reported:
on this data line-level ranking did not move the function ranking, but it names
a line. Test-harness code is never blamed. Confidence is half the top file's
score plus half its margin over the runner-up; it was fixed before any result
was seen and has not been tuned.

## How it is scored

* **Answer key** (`ground_truth.py`): the safety files the fix changed, and the
  functions in the buggy version that contain the changed or inserted lines.
* **Ties count against Errai**: an answer tied with four others at the top is
  reported as 5th.
* **Baselines**: guessing the file from the failing test's name
  (`test_toyota` → `toyota.h`), and picking at random.
* **Categories** (`data/labels.json`): each commit was labelled by hand from its
  message as either a defect / missing safety check, or an intended behaviour
  change (feature, refactor, tuning). The headline numbers use defects only; all
  numbers are reported.
* **Injected bugs** (`inject_bugs.py`): one comparison or logical operator flipped
  inside one safety function of today's code (`<` to `<=`, `&&` to `||`, ...),
  40 sites chosen at random with a fixed seed. Bugs no test catches are counted
  and reported, not scored. The answer is exact.
* **Commits**: `rank_commits.py` ranks the last 30 commits by whether they edited
  suspicious functions, and `ground_truth.py` labels introducing commits with
  `git blame` (SZZ). On this codebase blame often lands on mechanical MISRA
  refactors, so commit numbers are reported as experimental, not claimed.

## Known limits

* opendbc organises tests one file per car brand, so the test name often gives
  away the file. The useful signal on this codebase is the function, and bugs in
  shared code.
* Only failures the test suite can see are localisable. Bugs that no test
  catches are outside this benchmark.
* Commits whose old source cannot compile against the new test harness are
  recorded as `build_failed` in `runs/<sha>/status.json`, not silently dropped.
* For speed, the first full run replayed the 88 candidates that a quicker
  touched-tests-only screen had flagged (`data/candidates_prefiltered.json`).
  `replay.py` on `data/candidates_all.json` replays all 124.

## Run it

Linux, Python 3.11+, gcc, git.

```
git clone https://github.com/commaai/opendbc.git
pip install cffi numpy pycapnp pycryptodome tqdm tree-sitter tree-sitter-c pytest
python -m errai_replay.mine_candidates --repository opendbc --output data/candidates_all.json
python -m errai_replay.replay   --repository opendbc --candidates data/candidates_all.json --output runs
python -m errai_replay.inject_bugs --repository opendbc --count 40 --output runs_injected
python -m errai_replay.evaluate --repository opendbc --runs runs --labels data/labels.json --output results --injected-runs runs_injected
python -m errai_replay.build_demo --results results --output demo --repository opendbc
python -m pytest tests
```

## Layout

```
errai_replay/
  mine_candidates.py   which commits to replay
  replay.py            build fixed and buggy trees, run the traced suite on both
  inject_bugs.py       flip one operator in today's code, run the traced suite
  traced_build.py      compile opendbc's harness with function tracing
  trace/errai_trace.c  the basic-block tracing hook
  suite_runner.py      run the unmodified test suite, record per-test coverage
  localize.py          Ochiai ranking by line or by function, confidence
  rank_commits.py      rank recent commits by the suspicious code they edited
  ground_truth.py      what the real fix changed (read after ranking)
  evaluate.py          score every case, write results
  build_demo.py        copy results next to the demo page
  c_functions.py       C function line ranges (tree-sitter)
  git_history.py       git commands used above
tests/                 unit tests for the maths, parsing, git blame and the tracer
```
