"""Rank recent commits by how likely they introduced the bug.

An engineer facing a new failure asks "what changed recently?" and scans the
log. Errai does the same scan, but scores each commit by whether it touched the
code the failing tests point at (from localize.py):

  commit score = highest suspiciousness among the functions the commit edited
                 (or half the file's score, if it edited the file outside any function,
                 e.g. a message table)

Ties are broken by recency, newest first, which is also what a person would do.
Only history up to the buggy version is visible; the fix and anything after it
are not.
"""
from dataclasses import dataclass
from pathlib import Path

from errai_replay import git_history
from errai_replay.c_functions import functions_touching_lines
from errai_replay.localize import Localisation

RECENT_COMMIT_WINDOW = 30


@dataclass(frozen=True)
class SuspiciousCommit:
  sha: str
  subject: str
  date: str
  score: float
  reason: str   # e.g. "edited toyota_rx_hook (score 0.71)"


def rank_recent_commits(repository: Path, buggy_commit: str, localisation: Localisation) -> list[SuspiciousCommit]:
  function_score = {(function.source_file, function.name): function.score for function in localisation.functions}
  file_score = {suspicious_file.source_file: suspicious_file.score for suspicious_file in localisation.files}

  ranked = []
  window = git_history.recent_commits_touching_safety(repository, buggy_commit, RECENT_COMMIT_WINDOW)
  for recency_index, sha in enumerate(window):
    best_score = 0.0
    best_reason = 'did not touch code the failing tests ran'
    # A deleted file has no "after" version to look inside, so it cannot point at a function.
    for path in git_history.files_changed_in_commit(repository, sha, include_deleted=False):
      if not git_history.is_safety_source_file(path):
        continue
      changed = git_history.changed_lines_in_commit(repository, sha, path)
      source_after_commit = git_history.file_at_commit(repository, sha, path)
      touched_functions = functions_touching_lines(source_after_commit, changed.new_lines | changed.insertion_points)
      for function_name in sorted(touched_functions):  # sorted: same reason text on every run
        score = function_score.get((path, function_name), 0.0)
        if score > best_score:
          best_score = score
          best_reason = f'edited {function_name} in {Path(path).name} (suspiciousness {score:.2f})'
      if not touched_functions and file_score.get(path, 0.0) / 2 > best_score:
        best_score = file_score[path] / 2
        best_reason = f'edited {Path(path).name} outside any function (half its score)'
    ranked.append((recency_index, SuspiciousCommit(sha=sha, subject=git_history.commit_subject(repository, sha),
                                                   date=git_history.commit_date(repository, sha),
                                                   score=round(best_score, 4), reason=best_reason)))

  ranked.sort(key=lambda entry: (-entry[1].score, entry[0]))
  return [entry[1] for entry in ranked]
