"""What the real engineers changed: the answer key for each replayed bug.

Read only after Errai has produced its ranking. Three levels of answer:

  files      safety source files the fix changed
  functions  functions (in the buggy version) that contain the changed lines
  introducing_commits
             the commits that wrote the lines the fix had to remove or edit,
             found with `git blame` on the buggy version. This is the SZZ method
             (Sliwerski, Zimmermann, Zeller, 2005), the usual way research
             benchmarks label bug-introducing commits.

Two honest limits of SZZ, both handled explicitly:
  * a fix that only adds code (a missing check) removes nothing, so there is
    nothing to blame; such bugs get no commit answer and are left out of the
    commit score rather than guessed;
  * if blame lands on the commit that created the file (opendbc imported its
    safety code from another repository in 2025), the true origin is outside
    this history; those answers are also left out.
"""
from dataclasses import dataclass, field
from pathlib import Path

from errai_replay import git_history
from errai_replay.c_functions import functions_touching_lines


@dataclass
class FixGroundTruth:
  files: list[str]
  functions: set[tuple[str, str]] = field(default_factory=set)  # (source_file, function_name)
  lines: set[tuple[str, int]] = field(default_factory=set)      # (source_file, line in the buggy version)
  introducing_commits: set[str] = field(default_factory=set)
  commit_answer_note: str = ''  # why there is no commit answer, when there is none


def commit_that_created(repository: Path, path: str, as_of_commit: str) -> str:
  output = git_history.run_git(repository, 'log', '--diff-filter=A', '--format=%H', as_of_commit, '--', path)
  creating_commits = output.split()
  return creating_commits[-1] if creating_commits else ''


def ground_truth_for_fix(repository: Path, fix_commit: str, source_files: list[str]) -> FixGroundTruth:
  buggy_commit = git_history.parent_of(repository, fix_commit)
  truth = FixGroundTruth(files=sorted(source_files))
  blamed_only_file_creation = False

  for path in source_files:
    changed = git_history.changed_lines_in_commit(repository, fix_commit, path)
    buggy_source = git_history.file_at_commit(repository, buggy_commit, path)

    # Lines the fix edited, plus where it inserted new lines (the line before and
    # after the insertion point both belong to the function that received the code).
    lines_of_interest = set(changed.old_lines)
    for insertion_point in changed.insertion_points:
      lines_of_interest.add(insertion_point)
      lines_of_interest.add(insertion_point + 1)
    for function_name in functions_touching_lines(buggy_source, lines_of_interest):
      truth.functions.add((path, function_name))
    for line_number in lines_of_interest:
      truth.lines.add((path, line_number))

    if not changed.old_lines:
      continue  # pure insertion: nothing to blame in this file
    file_creator = commit_that_created(repository, path, buggy_commit)
    for introducing_commit in git_history.commits_that_last_touched(repository, buggy_commit, path, changed.old_lines):
      if introducing_commit == file_creator:
        blamed_only_file_creation = True
        continue
      truth.introducing_commits.add(introducing_commit)

  if not truth.introducing_commits:
    if blamed_only_file_creation:
      truth.commit_answer_note = 'bug predates this repository (blame reaches the commit that created the file)'
    else:
      truth.commit_answer_note = 'fix only adds code, so there is no line to blame'
  return truth
