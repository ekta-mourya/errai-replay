"""Rank C functions and files by how suspicious they are, from test results alone.

The method is spectrum-based fault localisation (Ochiai), a standard, well
studied technique. The idea fits in one sentence:

  code that is executed by the failing tests, and rarely by the passing
  tests, is where the bug most likely is.

For each piece of code:
  failed_and_ran  = failing tests that executed it
  passed_and_ran  = passing tests that executed it
  ochiai          = failed_and_ran / sqrt(total_failing_tests * (failed_and_ran + passed_and_ran))

A score of 1.0 means: every failing test ran it and no passing test did.

"Piece of code" can be two things (the `granularity` argument):
  'function'  whole functions. Two functions always run by the same tests tie.
  'line'      individual source lines, from basic-block coverage. A branch taken
              only by the failing test stands out from the rest of its function.
              A function's score is then the score of its most suspicious line.

The fix is never looked at here. Ground truth lives in ground_truth.py.
"""
import math
from dataclasses import dataclass

from errai_replay.git_history import is_safety_source_file

FAILING_OUTCOMES = ('failed', 'error')
GRANULARITIES = ('function', 'line')


@dataclass(frozen=True)
class SuspiciousFunction:
  name: str
  source_file: str
  score: float
  failed_and_ran: int        # for the function's most suspicious element
  passed_and_ran: int
  best_line: int | None      # most suspicious line, when ranking by line


@dataclass(frozen=True)
class SuspiciousFile:
  source_file: str
  score: float           # the score of the most suspicious function in the file
  top_function: str


@dataclass(frozen=True)
class Localisation:
  granularity: str
  failing_tests: list[str]
  passing_test_count: int
  functions: list[SuspiciousFunction]   # most suspicious first
  files: list[SuspiciousFile]           # most suspicious first
  confidence: float


def newly_failing_tests(buggy_outcomes: dict, known_failures: set[str]) -> list[str]:
  """Tests that fail now and are not on the known-failures list.

  Every CI system has tests that fail for reasons unrelated to the change under
  investigation (missing tools, environment). Engineers ignore those. Here the
  known-failures list is whatever already failed on the fixed tree.
  """
  failing = []
  for test_id, record in buggy_outcomes.items():
    if record['outcome'] in FAILING_OUTCOMES and test_id not in known_failures:
      failing.append(test_id)
  return sorted(failing)


def ochiai(failed_and_ran: int, passed_and_ran: int, total_failing: int) -> float:
  if failed_and_ran == 0 or total_failing == 0:
    return 0.0
  return failed_and_ran / math.sqrt(total_failing * (failed_and_ran + passed_and_ran))


def confidence_from_ranking(files: list[SuspiciousFile]) -> float:
  """How sure we are about the top file, from 0 to 1.

  Half of it is how strongly the failing tests point at the top file (its score),
  half is how clearly it beats the runner-up (relative margin). Fixed before any
  results were looked at; never tuned on the benchmark.
  """
  if not files or files[0].score == 0.0:
    return 0.0
  top_score = files[0].score
  runner_up_score = files[1].score if len(files) > 1 else 0.0
  margin = (top_score - runner_up_score) / top_score
  return round(0.5 * top_score + 0.5 * margin, 3)


def code_covered_by_test(block_offsets: list[int], block_locations: dict, granularity: str) -> set[tuple]:
  """The pieces of product code one test executed.

  Each piece is (source_file, function, line) when ranking by line, or
  (source_file, function, None) when ranking by function.
  """
  covered = set()
  for offset in block_offsets:
    location = block_locations.get(offset)
    if location is None or not is_safety_source_file(location['source_file']):
      continue  # test harness code is not where product bugs live
    line = location['line'] if granularity == 'line' else None
    covered.add((location['source_file'], location['function'], line))
  return covered


def _suspicion_order(piece: SuspiciousFunction) -> tuple:
  """Sort key, most suspicious first: higher score, then fewer passing tests, then the
  earlier line. The last part only breaks exact ties, but without it the choice would
  depend on Python's set order and could differ between runs."""
  return (-piece.score, piece.passed_and_ran, piece.best_line if piece.best_line is not None else 0)


def localise(buggy_outcomes: dict, known_failures: set[str], block_locations: dict, granularity: str) -> Localisation:
  """Rank functions and files.

  buggy_outcomes:   test id -> {'outcome': ..., 'blocks': [library offsets]}
  known_failures:   test ids to ignore (see newly_failing_tests)
  block_locations:  library offset -> {'source_file': ..., 'line': ..., 'function': ...}
  granularity:      'function' or 'line' (see the module docstring)
  """
  if granularity not in GRANULARITIES:
    raise ValueError(f'granularity must be one of {GRANULARITIES}')
  failing_tests = newly_failing_tests(buggy_outcomes, known_failures)
  failing_set = set(failing_tests)

  failed_and_ran_count = {}
  passed_and_ran_count = {}
  passing_test_count = 0
  for test_id, record in buggy_outcomes.items():
    is_failing = test_id in failing_set
    is_passing = record['outcome'] == 'passed'
    if is_passing:
      passing_test_count += 1
    if not (is_failing or is_passing):
      continue  # skipped tests, and known failures, tell us nothing
    for piece in code_covered_by_test(record['blocks'], block_locations, granularity):
      if is_failing:
        failed_and_ran_count[piece] = failed_and_ran_count.get(piece, 0) + 1
      else:
        passed_and_ran_count[piece] = passed_and_ran_count.get(piece, 0) + 1

  # Score every piece, then keep each function's most suspicious piece.
  best_piece_per_function = {}
  for piece in set(failed_and_ran_count) | set(passed_and_ran_count):
    failed_and_ran = failed_and_ran_count.get(piece, 0)
    passed_and_ran = passed_and_ran_count.get(piece, 0)
    candidate = SuspiciousFunction(name=piece[1], source_file=piece[0],
                                   score=round(ochiai(failed_and_ran, passed_and_ran, len(failing_tests)), 4),
                                   failed_and_ran=failed_and_ran, passed_and_ran=passed_and_ran, best_line=piece[2])
    function_key = (piece[0], piece[1])
    current_best = best_piece_per_function.get(function_key)
    if current_best is None or _suspicion_order(candidate) < _suspicion_order(current_best):
      best_piece_per_function[function_key] = candidate

  ranked_functions = list(best_piece_per_function.values())
  # Highest score first. On equal scores, fewer passing tests is more suspicious.
  # The name is the final tie-breaker so results are reproducible run to run.
  ranked_functions.sort(key=lambda function: (-function.score, function.passed_and_ran, function.name))

  best_function_per_file = {}
  for function in ranked_functions:
    if function.source_file not in best_function_per_file:
      best_function_per_file[function.source_file] = function
  # ranked_functions is sorted and dicts keep insertion order, so files come out sorted too.
  ranked_files = [SuspiciousFile(source_file=function.source_file, score=function.score, top_function=function.name)
                  for function in best_function_per_file.values()]

  return Localisation(granularity=granularity, failing_tests=failing_tests, passing_test_count=passing_test_count,
                      functions=ranked_functions, files=ranked_files,
                      confidence=confidence_from_ranking(ranked_files))


def pessimistic_rank(scores_in_order: list[float], position_of_answer: int) -> int:
  """1-based rank of the answer, counting every tie as ranked ahead of it.

  If the answer shares its score with four other items, we report it as 5th of
  those five, not 1st. This is the honest way to report top-k with ties.
  """
  answer_score = scores_in_order[position_of_answer]
  return sum(1 for score in scores_in_order if score >= answer_score)
