"""Put the latest results next to the demo page.

  python -m errai_replay.build_demo --results results --output demo --repository ../opendbc

The page (demo/index.html) loads these files from its own folder:
  bugs.json, summary.json, injected.json   copied from results/
  run.json                                 when and on what the results were produced,
                                           shown in the page's header
"""
import argparse
import json
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path

from errai_replay import git_history

INJECTED_SETS = ('injected', 'unseen_constant', 'unseen_arithmetic')


def run_details(results: Path, repository: Path) -> dict:
  """Facts for the page header: which opendbc commit, when, and how many replays of each outcome."""
  replay_statuses = json.loads((results / 'replay_status.json').read_text())
  outcome_counts = Counter()
  for status in replay_statuses:
    if status['result'] != 'replayed':
      outcome_counts['not_buildable'] += 1
    elif status.get('reproduced'):
      outcome_counts['reproduced'] += 1
    else:
      outcome_counts['no_test_changed'] += 1
  written_at = datetime.fromtimestamp((results / 'summary.json').stat().st_mtime).astimezone()
  return {
    'opendbc_commit': git_history.run_git(repository, 'rev-parse', '--short=8', 'HEAD').strip(),
    'opendbc_commit_date': git_history.run_git(repository, 'log', '-1', '--format=%ad', '--date=short').strip(),
    'results_written': written_at.strftime('%d %b %Y, %H:%M %Z'),
    'commits_replayed': len(replay_statuses),
    'reproduced': outcome_counts['reproduced'],
    'no_test_changed': outcome_counts['no_test_changed'],
    'not_buildable': outcome_counts['not_buildable'],
  }


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument('--results', type=Path, required=True)
  parser.add_argument('--output', type=Path, required=True)
  parser.add_argument('--repository', type=Path, required=True, help='the opendbc checkout the results came from')
  arguments = parser.parse_args()
  for name in ('bugs.json', 'summary.json'):
    shutil.copyfile(arguments.results / name, arguments.output / name)
  # The page shows every injected set in one list; each record carries its family.
  injected = []
  for name in INJECTED_SETS:
    if (arguments.results / f'{name}.json').exists():
      injected.extend(json.loads((arguments.results / f'{name}.json').read_text()))
  (arguments.output / 'injected.json').write_text(json.dumps(injected))
  (arguments.output / 'run.json').write_text(json.dumps(run_details(arguments.results, arguments.repository), indent=1))
  print(f'copied results into {arguments.output}')


if __name__ == '__main__':
  main()
