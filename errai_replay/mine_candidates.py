"""List the commits worth replaying.

A commit is a candidate when it
  * changed at least one safety C source file (not the test harness),
  * changed or added at least one safety test, and
  * only modified existing source files (no new or deleted files, so the old
    version of each file can be put back cleanly).

  python -m errai_replay.mine_candidates --repository ../opendbc --output candidates.json
"""
import argparse
import json
from pathlib import Path

from errai_replay import git_history


def candidate_commits(repository: Path) -> list[dict]:
  all_commits = git_history.run_git(repository, 'log', '--no-merges', '--format=%H', '--', 'opendbc/safety').split()
  candidates = []
  for commit in all_commits:
    name_status = git_history.run_git(repository, 'show', '--name-status', '--format=', '--no-renames', commit)
    source_files = []
    test_files = []
    only_modifications = True
    for line in name_status.splitlines():
      if not line.strip():
        continue
      change_kind = line.split('\t')[0]
      path = line.split('\t')[-1]
      if git_history.is_safety_source_file(path):
        source_files.append(path)
        if change_kind != 'M':
          only_modifications = False
      elif path.startswith(git_history.SAFETY_TEST_PREFIX + 'test_') and path.endswith('.py'):
        test_files.append(path)
    if source_files and test_files and only_modifications:
      candidates.append({
        'sha': commit,
        'date': git_history.commit_date(repository, commit),
        'subject': git_history.commit_subject(repository, commit),
        'source_files': source_files,
        'test_files': test_files,
      })
  return candidates


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument('--repository', type=Path, required=True)
  parser.add_argument('--output', type=Path, required=True)
  arguments = parser.parse_args()
  candidates = candidate_commits(arguments.repository)
  arguments.output.write_text(json.dumps(candidates, indent=1))
  print(f'{len(candidates)} candidate commits')


if __name__ == '__main__':
  main()
