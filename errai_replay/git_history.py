"""Small, explicit wrappers around the git commands the benchmark needs.

Everything here shells out to git so the behaviour matches what an engineer
would see on the command line. Nothing is cached; git is fast enough.
"""
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

SAFETY_SOURCE_PREFIX = 'opendbc/safety/'
SAFETY_TEST_PREFIX = 'opendbc/safety/tests/'

# A hunk header looks like: @@ -120,4 +120,6 @@ optional context
_HUNK_HEADER = re.compile(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', re.M)


def run_git(repository: Path, *arguments: str) -> str:
  completed = subprocess.run(['git', *arguments], cwd=repository, capture_output=True, text=True, check=True)
  return completed.stdout


def is_safety_source_file(path: str) -> bool:
  """Product code we localise into: C sources under opendbc/safety, not the test harness."""
  return path.startswith(SAFETY_SOURCE_PREFIX) and not path.startswith(SAFETY_TEST_PREFIX) and path.endswith(('.h', '.c'))


def file_at_commit(repository: Path, commit: str, path: str) -> str:
  return run_git(repository, 'show', f'{commit}:{path}')


def parent_of(repository: Path, commit: str) -> str:
  return run_git(repository, 'rev-parse', f'{commit}^').strip()


@dataclass
class ChangedLines:
  """Lines a commit changed in one file.

  old_lines: line numbers in the file *before* the commit that were removed or edited.
  new_lines: line numbers in the file *after* the commit that were added or edited.
  insertion_points: for pure insertions (nothing removed), the line in the old file
                    that the new code was inserted after. A fix that adds a missing
                    check has only these, and we still want to know where it went.
  """
  path: str
  old_lines: set[int] = field(default_factory=set)
  new_lines: set[int] = field(default_factory=set)
  insertion_points: set[int] = field(default_factory=set)


def parse_unified_diff(diff_text: str, path: str) -> ChangedLines:
  """Read a `git diff -U0` for a single file and collect the changed line numbers.

  With zero lines of context every hunk is exactly the changed region, so the
  header alone tells us the line numbers. A count of 0 means "no lines on this
  side" (a pure insertion or a pure deletion).
  """
  changed = ChangedLines(path)
  for header in _HUNK_HEADER.finditer(diff_text):
    old_start = int(header.group(1))
    old_count = int(header.group(2)) if header.group(2) is not None else 1
    new_start = int(header.group(3))
    new_count = int(header.group(4)) if header.group(4) is not None else 1
    if old_count == 0:
      # "-120,0" means the new lines were inserted after old line 120.
      changed.insertion_points.add(old_start)
    changed.old_lines.update(range(old_start, old_start + old_count))
    changed.new_lines.update(range(new_start, new_start + new_count))
  return changed


def changed_lines_in_commit(repository: Path, commit: str, path: str) -> ChangedLines:
  diff_text = run_git(repository, 'diff', '-U0', '--no-color', f'{commit}^', commit, '--', path)
  return parse_unified_diff(diff_text, path)


def files_changed_in_commit(repository: Path, commit: str, include_deleted: bool = True) -> list[str]:
  # --diff-filter=d (lower case) means "everything except deletions".
  filter_arguments = [] if include_deleted else ['--diff-filter=d']
  output = run_git(repository, 'show', '--name-only', '--format=', *filter_arguments, commit)
  return [line for line in output.splitlines() if line.strip()]


def commit_subject(repository: Path, commit: str) -> str:
  return run_git(repository, 'log', '-1', '--format=%s', commit).strip()


def commit_date(repository: Path, commit: str) -> str:
  return run_git(repository, 'log', '-1', '--format=%ad', '--date=short', commit).strip()


def recent_commits_touching_safety(repository: Path, before_commit: str, limit: int) -> list[str]:
  """The newest `limit` commits reachable from `before_commit` that changed safety source.

  This is the pool of "what changed recently?" an engineer would look through.
  Newest first. Includes `before_commit` itself.
  """
  output = run_git(repository, 'log', '--no-merges', '--format=%H', f'-{limit}', before_commit, '--',
                   'opendbc/safety/*.h', 'opendbc/safety/modes/*.h', 'opendbc/safety/*.c')
  return output.split()


def commits_that_last_touched(repository: Path, commit: str, path: str, line_numbers: set[int]) -> set[str]:
  """`git blame` on specific lines: which commits wrote these lines as of `commit`.

  This is the core of the SZZ method for finding the commit that introduced a bug:
  blame the lines the fix had to remove or edit.
  """
  introducing = set()
  for line_number in sorted(line_numbers):
    output = run_git(repository, 'blame', '-w', '--porcelain', '-L', f'{line_number},{line_number}', commit, '--', path)
    introducing.add(output.split(' ', 1)[0])
  return introducing
