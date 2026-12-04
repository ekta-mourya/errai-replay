# Architecture

Errai Replay answers one question an engineer asks after a red build:
**which function, and which line, most likely broke?** It answers from two
inputs only: which tests failed, and which lines of code every test executed.
It then checks its answer against the fix the original engineers wrote.

This page covers what the system is made of, what goes in and comes out of
each part, and why each design decision was taken.

## 1. System overview

```mermaid
flowchart LR
  subgraph Inputs
    R[(opendbc git history<br/>C safety code + Python tests)]
  end

  subgraph Build["Recreate each bug"]
    M[mine_candidates.py<br/>commits that changed safety<br/>code and its tests]
    P[replay.py<br/>fixed tree and buggy tree]
    I[inject_bugs.py<br/>one small change in<br/>today's code]
  end

  subgraph Observe["Run and observe"]
    T[traced_build.py<br/>compile with basic-block tracing]
    S[suite_runner.py<br/>run the unmodified test suite,<br/>record blocks per test]
    A[addr2line<br/>block address → file, line, function]
  end

  subgraph Rank["Errai ranks, blind"]
    L[localize.py<br/>Ochiai score per line,<br/>function = its best line]
    C[rank_commits.py<br/>recent commits that edited<br/>suspicious code]
  end

  subgraph Score["Unseal and score"]
    G[ground_truth.py<br/>what the real fix changed]
    E[evaluate.py<br/>ranks, baselines, confidence]
  end

  O[(results/*.json<br/>demo page)]

  R --> M --> P --> T
  R --> I --> T
  T --> S --> A --> L --> C --> E
  R --> G --> E --> O
```

The boundary that matters is between **Rank** and **Score**: nothing in
the ranking path reads the fix, its commit message or any later history.
`ground_truth.py` is only called by `evaluate.py`, after the ranking exists.

## 2. One case, end to end

```mermaid
sequenceDiagram
  autonumber
  participant Git as git history
  participant Replay as replay.py
  participant GCC as gcc + errai_trace.c
  participant Suite as suite_runner.py
  participant Errai as localize.py
  participant Truth as ground_truth.py

  Git->>Replay: fix commit F and its parent P
  Replay->>Replay: checkout F (fixed tree)
  Replay->>GCC: build traced library
  Replay->>Suite: run ~4,000 tests → outcomes only
  Replay->>Replay: put P's version of each changed safety file back (buggy tree, F's tests kept)
  Replay->>GCC: build traced library
  Replay->>Suite: run ~4,000 tests → outcome + blocks per test
  Suite-->>Errai: buggy run + known failures (tests already failing on the fixed tree)
  Errai-->>Errai: rank lines, functions, files; confidence
  Note over Errai,Truth: the ranking is fixed before the answer is read
  Git->>Truth: diff P → F
  Truth-->>Errai: files, functions and lines the fix changed
```

A case counts only if at least one test **passes on the fixed tree and fails
on the buggy tree**. That proves the recreated bug is real and visible to the
tests, which is the situation an engineer is in after a red build.

## 3. Components

| Module | Responsibility | Input | Output |
|---|---|---|---|
| `mine_candidates.py` | Find commits worth replaying | git repository | `candidates.json`: commits that changed safety C source *and* a safety test, modifying existing files only |
| `replay.py` | Recreate each historical bug and run the suite twice | candidates, repository | `runs/<sha>/`: `fixed.json.gz`, `buggy.json.gz`, `locations.json`, `functions.json`, `status.json` |
| `inject_bugs.py` | Make one small change in today's code, run the suite once | repository, family, count, seed | `runs_<set>/<id>/`: as above, plus `baseline.json.gz` for the clean tree |
| `traced_build.py` | Compile opendbc's own test harness with tracing | a checkout | `libsafety_traced.so`; block → source lookup via `addr2line` |
| `trace/errai_trace.c` | Record which basic blocks ran, per test | runs inside the library | a set of block addresses, read and reset between tests |
| `suite_runner.py` | Run the unmodified suite against the traced library | library path | per test: outcome, failure message, blocks executed (gzip JSON) |
| `localize.py` | Rank lines, functions and files; confidence | buggy run, known failures, block locations | `Localisation`: ranked functions (with best line), ranked files, confidence |
| `rank_commits.py` | Rank the last 30 commits by the suspicious code they edited | repository, buggy commit, localisation | ranked commits with a one-line reason each |
| `ground_truth.py` | Read what the fix changed (only after ranking) | repository, fix commit | files, functions and lines changed; bug-introducing commits by `git blame` |
| `evaluate.py` | Score every case; baselines; summaries | runs folders, labels | `results/bugs.json`, `results/<set>.json`, `results/summary.json`, `results/replay_status.json` |
| `build_demo.py` | Copy results next to the demo page | results, repository | `demo/*.json`, `demo/run.json` |
| `c_functions.py` | Start and end line of every C function (tree-sitter) | C source | function spans |
| `git_history.py` | The git commands above, in one place | repository | text |

## 4. How tracing works

opendbc tests its safety code by compiling
`opendbc/safety/tests/libsafety/safety.c` (which `#include`s every safety
header) into a shared library and calling it from Python through cffi.
Errai Replay reuses exactly that harness and changes one thing: the compiler
flags.

```mermaid
flowchart TB
  subgraph Library["libsafety_traced.so"]
    SC["safety.c + all safety headers<br/>gcc -O0 -g -fsanitize-coverage=trace-pc"]
    HK["errai_trace.c<br/>__sanitizer_cov_trace_pc()<br/>records the caller's address"]
    SC -- "call at the start of<br/>every basic block" --> HK
  end
  PY["suite_runner.py<br/>(test runner)"]
  T1["opendbc test<br/>e.g. test_toyota.test_rx_hook"]
  PY -- "errai_trace_reset()" --> HK
  PY -- "runs" --> T1 -- "cffi calls" --> SC
  PY -- "errai_trace_copy()" --> HK
  HK -- "block addresses" --> PY
  PY -- "addresses" --> A2L["addr2line<br/>→ file:line, function"]
```

* `-fsanitize-coverage=trace-pc` makes gcc insert a call to
  `__sanitizer_cov_trace_pc()` at the start of every basic block, a straight
  run of code between branches. Our hook (about 50 lines of C) stores the return address
  in a hash set. Reset before a test, read after it: that test's coverage.
* `-Wl,-Bsymbolic` makes the instrumented code call *our* hook even if another
  library in the process defines the same symbol.
* The test suite is not edited. `suite_runner.py` replaces one method,
  `cffi.FFI.dlopen`, so whatever path the harness asks to open, it gets the
  traced library. This works across every opendbc version replayed, from
  the SCons build era (2025) to today.
* `-O0 -g` matches opendbc's own test build and keeps one block per source
  line region, so addresses map back to lines reliably.

Cost: a traced run of the full suite (~4,000 tests) takes about 31 s on one
core of the machine used here. Ranking afterwards takes under a second.

## 5. The ranking

For every source line `s` of product code (test-harness code is excluded):

```
failed_and_ran(s) = failing tests that executed s
passed_and_ran(s) = passing tests that executed s
ochiai(s)         = failed_and_ran(s) / sqrt(total_failing × (failed_and_ran(s) + passed_and_ran(s)))
```

* A **function's** score is its best line's score; that line is reported.
  Lines that execute together (one straight run of code) always tie; the
  earliest of them is reported. That choice is conservative for the
  "line near the fix" measure and makes every run produce the same output.
* A **file's** score is its best function's score.
* **Ties** are broken by fewer passing tests, then by name, so output is
  identical run to run. When scored, ties count *against* Errai (section 6
  of [METHODOLOGY.md](METHODOLOGY.md)).
* **Known failures** are tests already failing on the clean tree (missing
  tools, environment). They are ignored, as an engineer would ignore them.
* **Confidence** = ½ × top file score + ½ × its margin over the runner-up.
  Fixed before any result was seen; never tuned.

Why Ochiai: it is the most studied spectrum-based fault localisation measure
(Abreu et al., 2007; Wong et al., *A Survey on Software Fault Localization*,
IEEE TSE 2016), it needs no training data, and every score can be explained
from two counts. Why lines rather than whole functions: two functions that
always run together get identical function-level scores; a branch that only
the failing test takes stands out at line level. Both are computed and both
are reported in the results.

## 6. What it is built on

| Component | Version used | Licence | Role |
|---|---|---|---|
| [opendbc](https://github.com/commaai/opendbc) | master `8bbfd0aa` (3 Dec 2026) and its history since Feb 2025 | MIT | code under test, tests, real fixes |
| gcc | system gcc on Linux x86-64 | GPL (tool only) | build with `-fsanitize-coverage=trace-pc` |
| binutils `nm`, `addr2line` | system | GPL (tool only) | symbols, block → line |
| Python | 3.11+ (developed on 3.13) | PSF | everything else |
| cffi | 2.x | MIT | how opendbc's tests call C |
| tree-sitter, tree-sitter-c | 0.2x | MIT | C function boundaries |
| numpy, pycapnp, pycryptodome | as opendbc requires | BSD / MIT | opendbc test dependencies |
| pytest | 8+ | MIT | Errai Replay's own unit tests |

No machine-learning model, no network service and no GPU are involved.

## 7. Adapting it to another code base

Three things are specific to opendbc, and each is in one place:

1. **Where product code lives**: `git_history.is_safety_source_file`.
2. **How the harness is compiled**: `traced_build.build_traced_library`
   (one C file that includes the code under test; include folders; flags).
3. **How tests are run and loaded**: `suite_runner.py` (Python `unittest`
   discovery; the `cffi.FFI.dlopen` redirect).

For a C or C++ component tested in software-in-the-loop with any framework
that can run one test at a time (GoogleTest, Unity, CppUTest, a SIL rig with
a test executor), the hook and the ranking are unchanged. Only these three
adapters need writing.
