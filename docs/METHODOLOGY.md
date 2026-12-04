# Methodology: how results are measured

The goal is a number an engineering team can check, not a number that looks
good. Everything below can be rerun from the repository.

## 1. Data sets

| Set | Where it comes from | How a bug is made | Used while building Errai? |
|---|---|---|---|
| **Historical** | opendbc commits since Feb 2025 that changed safety C code and its tests | Fixed tree with the old safety source put back; the commit's tests kept | Yes. Design decisions were made while looking at these |
| **Injected: operator** | opendbc master, 40 random sites, seed 2026 | One comparison or logical operator flipped (`<`→`<=`, `&&`→`\|\|`, …) | Yes, after the design was in place |
| **Injected: constant** | opendbc master, 25 random sites, seed 4242 | A compared limit off by one (`x > 100` → `x > 101`) | **No.** Added after every design decision; run once |
| **Injected: arithmetic** | opendbc master, 25 random sites, seed 4242 | A sign flipped in a calculation (`a + b` → `a - b`) | **No.** Added after every design decision; run once |

"Used while building" matters. The ranking has no trained parameters, but a
person still chose line-level over function-level and chose the confidence
formula. Those choices were made with the historical and operator sets in
view. The constant and arithmetic sets were generated afterwards with a new
seed and scored once, with no change to the code in between. They are the
out-of-sample result.

## 2. What counts as a case

* **Historical**: a test passes on the fixed tree and fails on the buggy
  tree. Commits where no test outcome changed (the fix was not covered by a
  test, or changed behaviour the tests do not observe) are counted and
  reported, not scored. Commits whose old source cannot compile against the
  new test harness are reported as `build_failed`.
* **Injected**: at least one test fails that passes on the clean tree.
  Changes that leave the suite green are reported as **gaps in the test
  suite**, not scored. Changes that do not compile, or crash the test
  process, are reported and not scored.

## 3. The answer key

Read only after Errai's ranking is fixed (`ground_truth.py`).

* **Files**: safety source files the fix changed.
* **Functions**: functions in the buggy version that contain a line the fix
  edited or removed, or the insertion point of a line it added (found with
  tree-sitter, so macros and comments between functions do not confuse it).
* **Lines**: the same lines, used for "top line within 3 lines of the fix".
* **Injected bugs**: the exact function and line that was changed.

A fix that touched several functions counts as found if any of them is
found. The demo page shows how many functions each fix touched, because a
broad fix is easier to hit.

## 4. Metrics

| Metric | Definition |
|---|---|
| Right function, ranked 1st | the best-placed answer function has rank 1 |
| Right function, top 3 | … rank ≤ 3 |
| Right file, top 3 | best-placed answer file has rank ≤ 3 |
| Top line within 3 lines | Errai's single top-ranked line is within ±3 lines of a line the fix changed, in the same file |
| Time to rank | wall time of ranking after the test run (the traced run itself is reported separately) |
| Confidence split | the hit rate when confidence ≥ 0.6 against below 0.6 |

**Ties count against Errai.** If the answer shares its score with four other
functions, it is reported at the worst position among them (5th), not the
best. This is the conservative convention in the fault-localisation
literature.

## 5. Baselines

Every result is shown next to what a person or a coin would do without Errai.

* **File from the test name.** opendbc names its tests after the car brand
  (`test_toyota.py` → `modes/toyota.h`). If the most common failing module
  name matches a source file, that is the guess.
* **Functions at random within that file.** The engineer opens the guessed
  file and reads functions in no particular order. The expected chance that
  the first three include an answer is computed exactly,
  `1 − C(n − k, 3) / C(n, 3)` for `n` functions and `k` answers.
* **Same data, ranked by whole function.** Isolates what line-level tracing
  adds.
* **Commits by recency alone.** For the experimental commit ranking.

## 6. Labels

Each reproduced historical commit was labelled by hand, from its commit
message, as either a **defect or missing safety check** or an **intended
change** (feature, refactor, new car, tuning). The labels and the one-line
reason for each are in `data/labels.json`. Headline numbers use defects;
intended changes are scored and reported separately. Anyone who disagrees
with a label can change it and rerun `evaluate.py`.

## 7. Threats to validity

* **Not the target domain.** opendbc is open safety C, not AUTOSAR Classic
  production code, and these are software-in-the-loop tests, not HIL.
* **Small historical sample.** 17 defects. Treat percentages as indications;
  the injected sets add 81 scored cases of known location (90 injected; the
  rest were caught by no test, did not compile, or crashed the test process,
  and are listed in results/summary.json).
* **Test names leak the file.** opendbc keeps one test module per brand, so
  file-level results are easy here. Function and line are the claims.
* **Injected bugs are simple.** One-token changes. Real bugs can span
  functions, timing and configuration.
* **Labels are judgement.** See section 6.
* **SZZ is noisy.** `git blame` often lands on mechanical refactors (MISRA
  clean-ups), so commit ranking is reported as experimental and not claimed.
* **Deferred data set.** opendbc's safety code lived in comma.ai's `panda`
  repository from 2017 to 2024. Replaying that history needs, for every
  commit, the matching version of opendbc's 2017–2024 tooling (a compiled
  Cython CAN packer and that era's DBC files). Patching around that would
  change the test harness, so it was not done. It is the next data set.
