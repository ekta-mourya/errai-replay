"""Replay historical safety commits: run the full traced test suite on the
fixed tree and on the buggy tree, and save both results.

  python -m errai_replay.replay --repository ../opendbc --candidates candidates.json --output runs/

For a candidate commit C with parent P:
  fixed tree = C exactly
  buggy tree = C, but every safety source file C changed is put back to P.
               C's tests stay, so a test added with the fix can expose the bug.
               (This is how the Defects4J benchmark builds its buggy versions.)

Output per commit, in runs/<sha>/:
  fixed.json.gz            per-test outcome on the fixed tree (only used as the known-failures list)
  buggy.json.gz            per-test outcome + basic blocks executed, on the buggy tree
  locations.json           block address -> source file, line, function (buggy build)
  functions.json           every function defined in the buggy build, with its file
  status.json              what happened, so failures are visible, not silent
"""
import argparse
import gzip
import json
import shutil
import subprocess
import sys
from multiprocessing import Pool
from pathlib import Path

from errai_replay import git_history
from errai_replay.traced_build import BuildFailed, build_traced_library, code_locations, traced_functions

SUITE_RUNNER = Path(__file__).parent / 'suite_runner.py'
SUITE_TIMEOUT_SECONDS = 900


def run_traced_suite(checkout: Path, library: Path, output: Path, outcomes_only: bool = False) -> None:
  tests_directory = checkout / 'opendbc/safety/tests'
  extra_arguments = ['--outcomes-only'] if outcomes_only else []
  subprocess.run([sys.executable, str(SUITE_RUNNER), '--library', str(library), '--output', str(output), *extra_arguments],
                 cwd=tests_directory, env={'PYTHONPATH': str(checkout), 'PATH': '/usr/bin:/bin', 'SAFETY_COVERAGE': '0'},
                 capture_output=True, text=True, timeout=SUITE_TIMEOUT_SECONDS, check=True)


def save_block_locations(library: Path, checkout: Path, run_path: Path, output: Path) -> None:
  """Translate every block address seen in a run into file, line and function."""
  with gzip.open(run_path, 'rt') as run_file:
    run = json.load(run_file)
  seen_offsets = set()
  for record in run['tests'].values():
    seen_offsets.update(record['blocks'])
  locations = code_locations(library, checkout, seen_offsets)
  output.write_text(json.dumps({str(offset): vars(location) for offset, location in locations.items()}))


def prepare_checkout(repository: Path, checkout: Path, commit: str) -> None:
  if checkout.exists():
    git_history.run_git(repository, 'worktree', 'remove', '--force', str(checkout))
  git_history.run_git(repository, 'worktree', 'add', '--detach', '--force', str(checkout), commit)


def put_back_parent_versions(repository: Path, checkout: Path, commit: str, source_files: list[str]) -> None:
  parent = git_history.parent_of(repository, commit)
  for path in source_files:
    (checkout / path).write_text(git_history.file_at_commit(repository, parent, path))


def replay_one(job: dict) -> dict:
  repository = Path(job['repository'])
  checkout = Path(job['checkout'])
  commit_directory = Path(job['output']) / job['sha']
  commit_directory.mkdir(parents=True, exist_ok=True)
  status = {'sha': job['sha'], 'subject': job['subject']}

  try:
    prepare_checkout(repository, checkout, job['sha'])
    fixed_library = build_traced_library(checkout, commit_directory / 'build_fixed')
    run_traced_suite(checkout, fixed_library, commit_directory / 'fixed.json.gz', outcomes_only=True)

    put_back_parent_versions(repository, checkout, job['sha'], job['source_files'])
    buggy_library = build_traced_library(checkout, commit_directory / 'build_buggy')
    functions = traced_functions(buggy_library, checkout)
    (commit_directory / 'functions.json').write_text(json.dumps([vars(function) for function in functions]))
    run_traced_suite(checkout, buggy_library, commit_directory / 'buggy.json.gz')
    save_block_locations(buggy_library, checkout, commit_directory / 'buggy.json.gz', commit_directory / 'locations.json')
    status['result'] = 'replayed'
  except BuildFailed as failure:
    status['result'] = 'build_failed'
    status['detail'] = str(failure)[-1500:]
  except subprocess.CalledProcessError as failure:
    status['result'] = 'suite_crashed'
    status['detail'] = (failure.stderr or '')[-1500:]
  except subprocess.TimeoutExpired:
    status['result'] = 'suite_timeout'

  # The compiled libraries are large and can be rebuilt; keep only the results.
  shutil.rmtree(commit_directory / 'build_fixed', ignore_errors=True)
  shutil.rmtree(commit_directory / 'build_buggy', ignore_errors=True)
  (commit_directory / 'status.json').write_text(json.dumps(status, indent=1))
  print(f"{job['sha'][:8]} {status['result']:<14} {job['subject'][:70]}", flush=True)
  return status


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument('--repository', type=Path, required=True)
  parser.add_argument('--candidates', type=Path, required=True)
  parser.add_argument('--output', type=Path, required=True)
  parser.add_argument('--workers', type=int, default=2)
  arguments = parser.parse_args()

  candidates = json.loads(arguments.candidates.read_text())
  jobs = []
  for index, candidate in enumerate(candidates):
    already_done = (arguments.output / candidate['sha'] / 'status.json').exists()
    if already_done:
      continue
    jobs.append({
      'repository': str(arguments.repository.resolve()),
      # Each worker process needs its own worktree; spread jobs over a fixed set of them.
      'checkout': str((arguments.output / f'_worktree_{index % arguments.workers}').resolve()),
      'output': str(arguments.output.resolve()),
      'sha': candidate['sha'],
      'subject': candidate['subject'],
      'source_files': candidate['source_files'],
    })

  # Jobs sharing a worktree must not run at the same time, so group them by worktree
  # and give each worker one group.
  groups = {}
  for job in jobs:
    groups.setdefault(job['checkout'], []).append(job)
  with Pool(arguments.workers) as pool:
    pool.map(_replay_group, list(groups.values()))


def _replay_group(jobs: list[dict]) -> None:
  for job in jobs:
    replay_one(job)


if __name__ == '__main__':
  main()
