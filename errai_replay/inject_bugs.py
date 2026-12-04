"""Inject small, realistic bugs into today's opendbc safety code and replay them.

Historical bugs are the strongest evidence but there are only so many. Injected
bugs show the method is not tuned to a handful of cases: we make one small
change inside one safety function, run the full traced suite, and keep the bug
if at least one test catches it. Ground truth is exact: we know the line we broke.

  python -m errai_replay.inject_bugs --repository ../opendbc --family operator --count 40 --output runs_injected/

Bug families, one change per bug:
  operator    comparison or logic flipped    <  -> <=, == -> !=, && -> ||, ...
  constant    off-by-one in a compared limit  x > 100  ->  x > 101
  arithmetic  sign flipped in a calculation   a + b  ->  a - b

The `operator` family was used while building Errai. `constant` and `arithmetic`
were added afterwards and kept out of every design decision, so they measure
Errai on mistakes it was never developed against.
"""
import re
import argparse
import json
import random
import shutil
import subprocess
from multiprocessing import Pool
from pathlib import Path

import tree_sitter
import tree_sitter_c

from errai_replay import git_history
from errai_replay.c_functions import function_spans
from errai_replay.replay import run_traced_suite, save_block_locations
from errai_replay.traced_build import BuildFailed, build_traced_library, traced_functions

OPERATOR_FLIPS = {'<': '<=', '<=': '<', '>': '>=', '>=': '>', '==': '!=', '!=': '==', '&&': '||', '||': '&&'}
ARITHMETIC_FLIPS = {'+': '-', '-': '+'}
COMPARISONS = ('<', '<=', '>', '>=', '==', '!=')
FAMILIES = ('operator', 'constant', 'arithmetic')
# A plain decimal integer with optional C suffixes: 100, 100U, 4096UL.
_DECIMAL_LITERAL = re.compile(r'^(\d+)([uUlL]*)$')
MODES_DIRECTORY = 'opendbc/safety/modes'
SHARED_SAFETY_FILES = ['opendbc/safety/safety.h', 'opendbc/safety/lateral.h', 'opendbc/safety/longitudinal.h']

_C_PARSER = tree_sitter.Parser(tree_sitter.Language(tree_sitter_c.language()))


def _site(path: str, source_code: str, function_name: str, node, replacement: str) -> dict:
  line_number = node.start_point.row + 1
  return {
    'path': path,
    'function': function_name,
    'line': line_number,
    'byte_start': node.start_byte,
    'byte_end': node.end_byte,
    'original': node.text.decode(),
    'replacement': replacement,
    'source_line': source_code.splitlines()[line_number - 1].strip(),
  }


def _replacement_for(node, family: str) -> str | None:
  """What this syntax node becomes for the given family, or None if it is not a site."""
  if family in ('operator', 'arithmetic'):
    if node.type != 'binary_expression':
      return None
    operator_node = node.child_by_field_name('operator')
    flips = OPERATOR_FLIPS if family == 'operator' else ARITHMETIC_FLIPS
    return flips.get(operator_node.type) if operator_node is not None else None
  # family == 'constant': a decimal literal that is one side of a comparison.
  if node.type != 'number_literal' or node.parent is None or node.parent.type != 'binary_expression':
    return None
  parent_operator = node.parent.child_by_field_name('operator')
  if parent_operator is None or parent_operator.type not in COMPARISONS:
    return None
  literal = _DECIMAL_LITERAL.match(node.text.decode())
  if literal is None:
    return None
  return f'{int(literal.group(1)) + 1}{literal.group(2)}'


def mutation_sites(path: str, source_code: str, family: str) -> list[dict]:
  """Every place inside a function body where `family` can make one small change."""
  if family not in FAMILIES:
    raise ValueError(f'family must be one of {FAMILIES}')
  spans = function_spans(source_code)
  tree = _C_PARSER.parse(source_code.encode())
  sites = []
  nodes_to_visit = [tree.root_node]
  while nodes_to_visit:
    node = nodes_to_visit.pop()
    nodes_to_visit.extend(node.children)
    replacement = _replacement_for(node, family)
    if replacement is None:
      continue
    # For operator flips we change only the operator token, not the whole expression.
    changed_node = node.child_by_field_name('operator') if family in ('operator', 'arithmetic') else node
    line_number = changed_node.start_point.row + 1
    enclosing = [span for span in spans if span.contains(line_number)]
    if not enclosing:
      continue  # code in macros or initialisers is out of scope
    sites.append(_site(path, source_code, enclosing[0].name, changed_node, replacement))
  return sites


def choose_injections(repository: Path, commit: str, count: int, seed: int, family: str) -> list[dict]:
  """A reproducible random sample of mutation sites across safety source files."""
  mode_files = git_history.run_git(repository, 'ls-tree', '--name-only', commit, MODES_DIRECTORY + '/').split()
  all_sites = []
  for path in sorted(mode_files + SHARED_SAFETY_FILES):
    if not git_history.is_safety_source_file(path):
      continue
    all_sites.extend(mutation_sites(path, git_history.file_at_commit(repository, commit, path), family))
  generator = random.Random(seed)
  chosen = generator.sample(all_sites, min(count, len(all_sites)))
  for index, site in enumerate(chosen):
    site['id'] = f'{family}-{index + 1:03d}'
    site['family'] = family
  return chosen


def apply_injection(checkout: Path, site: dict) -> None:
  path = checkout / site['path']
  source_bytes = path.read_bytes()
  path.write_bytes(source_bytes[:site['byte_start']] + site['replacement'].encode() + source_bytes[site['byte_end']:])


def replay_injection(job: dict) -> None:
  repository = Path(job['repository'])
  checkout = Path(job['checkout'])
  site = job['site']
  bug_directory = Path(job['output']) / site['id']
  bug_directory.mkdir(parents=True, exist_ok=True)
  status = dict(site, base_commit=job['commit'])

  git_history.run_git(repository, 'worktree', 'add', '--detach', '--force', str(checkout), job['commit'])
  try:
    apply_injection(checkout, site)
    library = build_traced_library(checkout, bug_directory / 'build')
    functions = traced_functions(library, checkout)
    (bug_directory / 'functions.json').write_text(json.dumps([vars(function) for function in functions]))
    run_traced_suite(checkout, library, bug_directory / 'buggy.json.gz')
    save_block_locations(library, checkout, bug_directory / 'buggy.json.gz', bug_directory / 'locations.json')
    status['result'] = 'replayed'
  except BuildFailed as failure:
    status['result'] = 'build_failed'
    status['detail'] = str(failure)[-1000:]
  except subprocess.CalledProcessError as failure:
    status['result'] = 'suite_crashed'
    status['detail'] = (failure.stderr or '')[-1000:]
  finally:
    git_history.run_git(repository, 'worktree', 'remove', '--force', str(checkout))
    shutil.rmtree(bug_directory / 'build', ignore_errors=True)
  (bug_directory / 'status.json').write_text(json.dumps(status, indent=1))
  print(f"{site['id']} {status['result']:<12} {site['function']}: {site['original']} -> {site['replacement']}", flush=True)


def _replay_group(jobs: list[dict]) -> None:
  for job in jobs:
    replay_injection(job)


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument('--repository', type=Path, required=True)
  parser.add_argument('--output', type=Path, required=True)
  parser.add_argument('--count', type=int, default=40)
  parser.add_argument('--seed', type=int, default=2026)
  parser.add_argument('--family', choices=FAMILIES, default='operator')
  parser.add_argument('--workers', type=int, default=2)
  arguments = parser.parse_args()

  commit = git_history.run_git(arguments.repository, 'rev-parse', 'HEAD').strip()
  # The test suite runs from inside the checkout, so every path handed to it must be absolute.
  arguments.output = arguments.output.resolve()
  arguments.output.mkdir(parents=True, exist_ok=True)

  # The clean tree's results double as the "known failures" list for every injected bug.
  baseline_path = arguments.output / 'baseline.json.gz'
  if not baseline_path.exists():
    checkout = (arguments.output / '_worktree_baseline').resolve()
    git_history.run_git(arguments.repository, 'worktree', 'add', '--detach', '--force', str(checkout), commit)
    library = build_traced_library(checkout, arguments.output / '_baseline_build')
    run_traced_suite(checkout, library, baseline_path, outcomes_only=True)
    git_history.run_git(arguments.repository, 'worktree', 'remove', '--force', str(checkout))
    shutil.rmtree(arguments.output / '_baseline_build', ignore_errors=True)

  sites = choose_injections(arguments.repository, commit, arguments.count, arguments.seed, arguments.family)
  groups = [[] for _ in range(arguments.workers)]
  for index, site in enumerate(sites):
    if (arguments.output / site['id'] / 'status.json').exists():
      continue
    worker = index % arguments.workers
    groups[worker].append({
      'repository': str(arguments.repository.resolve()), 'commit': commit, 'site': site,
      'checkout': str((arguments.output / f'_worktree_{worker}').resolve()),
      'output': str(arguments.output.resolve()),
    })
  with Pool(arguments.workers) as pool:
    pool.map(_replay_group, groups)


if __name__ == '__main__':
  main()
