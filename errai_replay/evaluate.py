"""Score Errai on every replayed bug, then compare with the real fix.

  python -m errai_replay.evaluate --repository ../opendbc --runs runs/ --labels data/labels.json --output results/

Order of work for each bug, which matters for honesty:
  1. Errai ranks files, functions and commits using only the buggy test run
     and the history up to the buggy version.
  2. Only then is the real fix read (ground_truth.py) and compared.

Errai's answer comes from line-level ranking (basic-block coverage). The same
data is also ranked at function level, and both are reported, so the effect of
the finer granularity is visible rather than assumed.

Writes results/bugs.json (one record per bug) and results/summary.json.
"""
import argparse
import gzip
import json
import math
import time
from pathlib import Path

from errai_replay import git_history
from errai_replay.ground_truth import ground_truth_for_fix
from errai_replay.localize import localise, newly_failing_tests, pessimistic_rank
from errai_replay.rank_commits import rank_recent_commits


PRIMARY_GRANULARITY = 'line'
COMPARISON_GRANULARITY = 'function'
NEAR_LINE_TOLERANCE = 3


def read_gzip_json(path: Path) -> dict:
  with gzip.open(path, 'rt') as json_file:
    return json.load(json_file)


def read_block_locations(path: Path) -> dict[int, dict]:
  # JSON keys are strings; block offsets are integers everywhere else.
  return {int(offset): location for offset, location in json.loads(path.read_text()).items()}


def load_run(commit_directory: Path) -> dict:
  return {
    'fixed': read_gzip_json(commit_directory / 'fixed.json.gz'),
    'buggy': read_gzip_json(commit_directory / 'buggy.json.gz'),
    'locations': read_block_locations(commit_directory / 'locations.json'),
    'functions': json.loads((commit_directory / 'functions.json').read_text()),
  }


def top_line_is_near_fix(localisation, truth_lines: set[tuple[str, int]]) -> bool:
  """Does Errai's single most suspicious line sit within a few lines of what the fix changed?"""
  if not localisation.functions or localisation.functions[0].best_line is None:
    return False
  top = localisation.functions[0]
  return any(path == top.source_file and abs(line - top.best_line) <= NEAR_LINE_TOLERANCE for path, line in truth_lines)


def best_rank(ranked_items: list, scores: list[float], is_answer) -> int | None:
  """Pessimistic rank of the highest-placed correct item, or None if none is ranked."""
  ranks = [pessimistic_rank(scores, position) for position, item in enumerate(ranked_items) if is_answer(item)]
  return min(ranks) if ranks else None


def chance_of_top3_by_random_guess(item_count: int, answer_count: int) -> float:
  """Probability that 3 items picked at random include at least one answer."""
  if answer_count == 0:
    return 0.0
  if item_count <= 3:
    return 1.0
  misses = math.comb(item_count - answer_count, 3) if item_count - answer_count >= 3 else 0
  return 1 - misses / math.comb(item_count, 3)


def guess_file_from_test_names(failing_tests: list[str], all_files: list[str]) -> list[str]:
  """What an engineer might guess from the failing test names alone.

  test_toyota.TestToyotaSafety.test_rx_hook  ->  modes/toyota.h
  Used as a baseline: if Errai cannot beat this at file level, it should say so.
  """
  module_counts = {}
  for test_id in failing_tests:
    module = test_id.split('.')[0].removeprefix('test_')
    module_counts[module] = module_counts.get(module, 0) + 1
  most_common_module = max(module_counts, key=module_counts.get) if module_counts else ''
  return [path for path in all_files if Path(path).stem == most_common_module]


def evaluate_bug(repository: Path, commit_directory: Path, label: dict) -> dict | None:
  status = json.loads((commit_directory / 'status.json').read_text())
  if status['result'] != 'replayed':
    return None
  run = load_run(commit_directory)
  known_failures = set(newly_failing_tests(run['fixed']['tests'], known_failures=set()))
  fix_commit = status['sha']
  buggy_commit = git_history.parent_of(repository, fix_commit)

  # Step 1: Errai's answer, from the buggy run and earlier history only.
  started = time.perf_counter()
  localisation = localise(run['buggy']['tests'], known_failures, run['locations'], PRIMARY_GRANULARITY)
  if not localisation.failing_tests:
    return None  # the bug did not show up in the tests; nothing to localise
  suspicious_commits = rank_recent_commits(repository, buggy_commit, localisation)
  errai_seconds = time.perf_counter() - started

  # Step 2: the answer key.
  source_files = [path for path in git_history.files_changed_in_commit(repository, fix_commit)
                  if git_history.is_safety_source_file(path)]
  truth = ground_truth_for_fix(repository, fix_commit, source_files)

  commit_rank = None
  commit_rank_by_recency = None
  if truth.introducing_commits:
    commit_scores = [commit.score for commit in suspicious_commits]
    commit_rank = best_rank(suspicious_commits, commit_scores, lambda item: item.sha in truth.introducing_commits)
    window = git_history.recent_commits_touching_safety(repository, buggy_commit, len(suspicious_commits))
    recency_positions = [position + 1 for position, sha in enumerate(window) if sha in truth.introducing_commits]
    commit_rank_by_recency = min(recency_positions) if recency_positions else None

  record = {
    'kind': 'historical',
    'sha': fix_commit,
    'buggy_sha': buggy_commit,
    'subject': status['subject'],
    'date': git_history.commit_date(repository, fix_commit),
    'category': label.get('category', 'unlabelled'),
    'category_reason': label.get('reason', ''),
    'test_run_seconds': run['buggy']['seconds'],
    'errai_seconds': round(errai_seconds, 2),
    'errai_commits': [vars(item) for item in suspicious_commits[:5]],
    'truth_commits': sorted(truth.introducing_commits),
    'truth_commit_note': truth.commit_answer_note,
    'commit_rank': commit_rank,
    'commit_rank_by_recency': commit_rank_by_recency,
    'commit_window': len(suspicious_commits),
    'fix_diff': fix_diff_for_display(repository, fix_commit, truth.files),
  }
  record.update(score_against_answer(localisation, run['buggy']['tests'], truth.files, truth.functions, run['functions']))
  record['top_line_near_fix'] = top_line_is_near_fix(localisation, truth.lines)
  record['comparison'] = compare_granularity(run['buggy']['tests'], known_failures, run['locations'], truth.files, truth.functions)
  return record


def compare_granularity(buggy_tests: dict, known_failures: set[str], block_locations: dict,
                        truth_files: list[str], truth_functions: set[tuple[str, str]]) -> dict:
  """The same bug ranked at function level, for the side-by-side in the summary."""
  localisation = localise(buggy_tests, known_failures, block_locations, COMPARISON_GRANULARITY)
  function_scores = [function.score for function in localisation.functions]
  file_scores = [suspicious_file.score for suspicious_file in localisation.files]
  return {
    'granularity': COMPARISON_GRANULARITY,
    'function_rank': best_rank(localisation.functions, function_scores, lambda item: (item.source_file, item.name) in truth_functions),
    'file_rank': best_rank(localisation.files, file_scores, lambda item: item.source_file in truth_files),
    'confidence': localisation.confidence,
  }


def score_against_answer(localisation, buggy_tests: dict, truth_files: list[str],
                         truth_functions: set[tuple[str, str]], defined_functions: list[dict]) -> dict:
  """Ranks of the right answer in Errai's lists, plus the two baselines. Shared by
  historical and injected bugs so both are scored in exactly the same way."""
  file_scores = [suspicious_file.score for suspicious_file in localisation.files]
  file_rank = best_rank(localisation.files, file_scores, lambda item: item.source_file in truth_files)
  function_scores = [function.score for function in localisation.functions]
  function_rank = best_rank(localisation.functions, function_scores,
                            lambda item: (item.source_file, item.name) in truth_functions)

  all_files = [suspicious_file.source_file for suspicious_file in localisation.files]
  guessed_files = guess_file_from_test_names(localisation.failing_tests, all_files)

  # Function-level baseline: the engineer guesses the file from the test name, then
  # reads its functions in no particular order. Chance that 3 random functions from
  # that file include an answer function.
  baseline_function_top3 = 0.0
  if guessed_files:
    functions_in_guessed_file = {function['name'] for function in defined_functions if function['source_file'] == guessed_files[0]}
    answers_in_guessed_file = {name for path, name in truth_functions if path == guessed_files[0]}
    baseline_function_top3 = chance_of_top3_by_random_guess(len(functions_in_guessed_file), len(answers_in_guessed_file))

  return {
    'tests_run': len(buggy_tests),
    'failing_tests': localisation.failing_tests,
    'failure_messages': {test_id: buggy_tests[test_id].get('message', '') for test_id in localisation.failing_tests[:10]},
    'confidence': localisation.confidence,
    'errai_files': [vars(item) for item in localisation.files[:5]],
    'errai_functions': [vars(item) for item in localisation.functions[:8]],
    'truth_files': sorted(truth_files),
    'truth_functions': sorted([list(pair) for pair in truth_functions]),
    'file_rank': file_rank,
    'function_rank': function_rank,
    'files_considered': len(all_files),
    'random_top3_chance': round(chance_of_top3_by_random_guess(len(all_files), len(truth_files)), 3),
    'test_name_guess': guessed_files,
    'test_name_guess_correct': any(path in truth_files for path in guessed_files),
    'baseline_function_top3_chance': round(baseline_function_top3, 3),
  }


def evaluate_injected_bug(injected_directory: Path, known_failures: set[str]) -> dict | None:
  """Score one injected bug. The answer is exact: the function we broke."""
  status = json.loads((injected_directory / 'status.json').read_text())
  if status['result'] != 'replayed':
    return None
  buggy = read_gzip_json(injected_directory / 'buggy.json.gz')
  defined_functions = json.loads((injected_directory / 'functions.json').read_text())
  block_locations = read_block_locations(injected_directory / 'locations.json')

  started = time.perf_counter()
  localisation = localise(buggy['tests'], known_failures, block_locations, PRIMARY_GRANULARITY)
  errai_seconds = time.perf_counter() - started
  if not localisation.failing_tests:
    return None  # no test noticed this change (a surviving mutant)

  record = {
    'kind': 'injected',
    'sha': status['id'],
    'subject': f"{status['function']}: '{status['original']}' changed to '{status['replacement']}'",
    'date': '',
    'category': status.get('family', 'operator'),
    'category_reason': f"Injected on line {status['line']}: {status['source_line']}",
    'test_run_seconds': buggy['seconds'],
    'errai_seconds': round(errai_seconds, 3),
    'fix_diff': (f"--- {status['path']} line {status['line']}\n"
                 f"- {status['source_line']}\n"
                 f"+ (same line with '{status['original']}' changed to '{status['replacement']}')"),
  }
  truth_functions = {(status['path'], status['function'])}
  record.update(score_against_answer(localisation, buggy['tests'], [status['path']], truth_functions, defined_functions))
  record['top_line_near_fix'] = top_line_is_near_fix(localisation, {(status['path'], status['line'])})
  record['comparison'] = compare_granularity(buggy['tests'], known_failures, block_locations, [status['path']], truth_functions)
  return record


MAX_DIFF_LINES_SHOWN = 160


def fix_diff_for_display(repository: Path, fix_commit: str, source_files: list[str]) -> str:
  """The real fix, source files only, for the reveal step of the demo."""
  diff_text = git_history.run_git(repository, 'diff', '--no-color', '-U2', f'{fix_commit}^', fix_commit, '--', *source_files)
  lines = diff_text.splitlines()
  if len(lines) > MAX_DIFF_LINES_SHOWN:
    lines = lines[:MAX_DIFF_LINES_SHOWN] + [f'... ({len(lines) - MAX_DIFF_LINES_SHOWN} more lines on GitHub)']
  return '\n'.join(lines)


def evaluate_injected_set(set_folder: Path) -> tuple[list[dict], list[dict], list[dict]]:
  """Score every injected bug in one folder written by inject_bugs.py.

  Returns (scored bugs, bugs no test caught, bugs that did not build or crashed).
  """
  baseline = read_gzip_json(set_folder / 'baseline.json.gz')
  known_failures = set(newly_failing_tests(baseline['tests'], known_failures=set()))
  injected_bugs = []
  not_caught = []       # replayed, but no test failed: a gap in the test suite
  not_replayed = []     # did not compile, or crashed the test process
  for injected_directory in sorted(set_folder.iterdir()):
    if injected_directory.name.startswith('_') or not (injected_directory / 'status.json').exists():
      continue  # worktrees and the baseline build
    status = json.loads((injected_directory / 'status.json').read_text())
    if status['result'] != 'replayed':
      not_replayed.append({'id': status['id'], 'result': status['result'], 'function': status['function']})
      continue
    record = evaluate_injected_bug(injected_directory, known_failures)
    if record is None:
      not_caught.append({'id': status['id'], 'path': status['path'], 'function': status['function'],
                         'line': status['line'], 'change': f"{status['original']} -> {status['replacement']}",
                         'source_line': status['source_line']})
      continue
    injected_bugs.append(record)
  return injected_bugs, not_caught, not_replayed


def within(rank: int | None, limit: int) -> bool:
  return rank is not None and rank <= limit


def summarise(bugs: list[dict]) -> dict:
  def share(predicate, population) -> str:
    hits = sum(1 for bug in population if predicate(bug))
    return f'{hits}/{len(population)}'

  with_function_answer = [bug for bug in bugs if bug['truth_functions']]
  with_commit_answer = [bug for bug in bugs if bug.get('truth_commits')]
  high_confidence = [bug for bug in bugs if bug['confidence'] >= 0.6]
  low_confidence = [bug for bug in bugs if bug['confidence'] < 0.6]
  test_run_times = sorted(bug['test_run_seconds'] for bug in bugs)
  errai_times = sorted(bug['errai_seconds'] for bug in bugs)
  return {
    'bugs': len(bugs),
    'file_top1': share(lambda bug: within(bug['file_rank'], 1), bugs),
    'file_top3': share(lambda bug: within(bug['file_rank'], 3), bugs),
    'function_top1': share(lambda bug: within(bug['function_rank'], 1), with_function_answer),
    'function_top3': share(lambda bug: within(bug['function_rank'], 3), with_function_answer),
    'function_top5': share(lambda bug: within(bug['function_rank'], 5), with_function_answer),
    'function_top3_when_ranking_whole_functions': share(lambda bug: within(bug['comparison']['function_rank'], 3), with_function_answer),
    'function_top1_when_ranking_whole_functions': share(lambda bug: within(bug['comparison']['function_rank'], 1), with_function_answer),
    'top_line_within_3_lines_of_fix': share(lambda bug: bug['top_line_near_fix'], bugs),
    'commit_top3': share(lambda bug: within(bug['commit_rank'], 3), with_commit_answer),
    'commit_top3_by_recency_alone': share(lambda bug: within(bug['commit_rank_by_recency'], 3), with_commit_answer),
    'baseline_test_name_guess_file': share(lambda bug: bug['test_name_guess_correct'], bugs),
    'baseline_function_top3_expected': round(sum(bug['baseline_function_top3_chance'] for bug in with_function_answer) / max(len(with_function_answer), 1), 3),
    'baseline_random_file_top3_expected': round(sum(bug['random_top3_chance'] for bug in bugs) / max(len(bugs), 1), 3),
    'file_top3_when_confidence_at_least_0.6': share(lambda bug: within(bug['file_rank'], 3), high_confidence),
    'file_top3_when_confidence_below_0.6': share(lambda bug: within(bug['file_rank'], 3), low_confidence),
    'median_test_run_seconds': test_run_times[len(test_run_times) // 2] if test_run_times else None,
    'median_errai_seconds': errai_times[len(errai_times) // 2] if errai_times else None,
  }


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument('--repository', type=Path, required=True)
  parser.add_argument('--runs', type=Path, required=True)
  parser.add_argument('--labels', type=Path, required=True)
  parser.add_argument('--output', type=Path, required=True)
  parser.add_argument('--injected-runs', nargs='*', default=[], metavar='NAME=FOLDER',
                      help='output folders of inject_bugs.py, each scored under its own name, e.g. injected=runs_injected')
  arguments = parser.parse_args()

  labels = json.loads(arguments.labels.read_text()) if arguments.labels.exists() else {}
  bugs = []
  replay_statuses = []
  for commit_directory in sorted(arguments.runs.iterdir()):
    if not (commit_directory / 'status.json').exists():
      continue
    replay_statuses.append(json.loads((commit_directory / 'status.json').read_text()))
    label = labels.get(commit_directory.name[:8], {})
    bug = evaluate_bug(arguments.repository, commit_directory, label)
    replay_statuses[-1]['reproduced'] = bug is not None
    if bug is not None:
      bugs.append(bug)
      print(f"{bug['sha'][:8]} file#{bug['file_rank']} fn#{bug['function_rank']} commit#{bug['commit_rank']} "
            f"conf {bug['confidence']:.2f}  {bug['subject'][:60]}", flush=True)

  bugs.sort(key=lambda bug: bug['date'], reverse=True)
  arguments.output.mkdir(parents=True, exist_ok=True)
  (arguments.output / 'bugs.json').write_text(json.dumps(bugs, indent=1))
  # Every replay attempt, including the ones that did not build or did not reproduce,
  # so nothing is silently dropped. Raw per-test runs stay out of git (about 2 MB each).
  (arguments.output / 'replay_status.json').write_text(json.dumps(replay_statuses, indent=1))
  summary = {'all_reproduced': summarise(bugs)}
  for category in sorted({bug['category'] for bug in bugs}):
    summary[category] = summarise([bug for bug in bugs if bug['category'] == category])

  unseen_bugs = []   # sets named unseen_* are also reported together
  for injected_set in arguments.injected_runs:
    set_name = injected_set.split('=', 1)[0]
    set_folder = Path(injected_set.split('=', 1)[1])
    injected_bugs, not_caught, not_replayed = evaluate_injected_set(set_folder)
    (arguments.output / f'{set_name}.json').write_text(json.dumps(injected_bugs, indent=1))
    summary[set_name] = summarise(injected_bugs)
    summary[set_name]['not_caught_by_any_test'] = not_caught
    summary[set_name]['not_replayed'] = not_replayed
    if set_name.startswith('unseen_'):
      unseen_bugs.extend(injected_bugs)
  if unseen_bugs:
    summary['unseen_combined'] = summarise(unseen_bugs)

  (arguments.output / 'summary.json').write_text(json.dumps(summary, indent=1))
  print(json.dumps(summary, indent=1))


if __name__ == '__main__':
  main()
