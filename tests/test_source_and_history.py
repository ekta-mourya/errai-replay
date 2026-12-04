"""Parsing C functions and git diffs, and blaming lines in a throwaway git repository."""
import subprocess
from pathlib import Path

from errai_replay import git_history
from errai_replay.c_functions import function_spans, functions_touching_lines
from errai_replay.evaluate import chance_of_top3_by_random_guess, guess_file_from_test_names
from errai_replay.ground_truth import ground_truth_for_fix

SAFETY_HEADER = """\
#include "safety.h"

#define MAX_TORQUE 1500

static bool toyota_rx_hook(const CANPacket_t *msg) {
  int speed = GET_BYTE(msg, 2);
  return speed > 0;
}

#ifdef ALLOW_DEBUG
static bool toyota_debug(void) {
  return true;
}
#endif

static bool *pointer_returning(void) { return 0; }
"""


def test_function_spans_cover_whole_definitions():
  spans = {span.name: span for span in function_spans(SAFETY_HEADER)}
  assert (spans['toyota_rx_hook'].first_line, spans['toyota_rx_hook'].last_line) == (5, 8)
  assert 'toyota_debug' in spans          # inside #ifdef
  assert 'pointer_returning' in spans     # name behind a pointer declarator


def test_lines_outside_functions_belong_to_none():
  assert functions_touching_lines(SAFETY_HEADER, {3}) == set()   # the #define
  assert functions_touching_lines(SAFETY_HEADER, {6, 11}) == {'toyota_rx_hook', 'toyota_debug'}


def test_unified_diff_line_numbers():
  diff = (
    '@@ -10,2 +10,3 @@ static bool f(void) {\n'
    '@@ -20 +21 @@\n'          # single line edited: count omitted means 1
    '@@ -30,0 +32,2 @@\n'      # pure insertion after old line 30
  )
  changed = git_history.parse_unified_diff(diff, 'x.h')
  assert changed.old_lines == {10, 11, 20}
  assert changed.new_lines == {10, 11, 12, 21, 32, 33}
  assert changed.insertion_points == {30}


def test_random_guess_chance():
  assert chance_of_top3_by_random_guess(item_count=3, answer_count=1) == 1.0
  assert abs(chance_of_top3_by_random_guess(item_count=10, answer_count=1) - 0.3) < 1e-9
  assert chance_of_top3_by_random_guess(item_count=10, answer_count=0) == 0.0


def test_file_guess_from_test_names_maps_module_to_mode_file():
  files = ['opendbc/safety/modes/toyota.h', 'opendbc/safety/modes/honda.h', 'opendbc/safety/safety.h']
  failing = ['test_toyota.TestToyotaSafety.test_rx_hook', 'test_toyota.TestToyotaAltBrake.test_rx_hook']
  assert guess_file_from_test_names(failing, files) == ['opendbc/safety/modes/toyota.h']


def _git(repository: Path, *arguments: str) -> str:
  return subprocess.run(['git', *arguments], cwd=repository, check=True, capture_output=True, text=True).stdout


def _commit_file(repository: Path, path: str, text: str, message: str) -> str:
  full_path = repository / path
  full_path.parent.mkdir(parents=True, exist_ok=True)
  full_path.write_text(text)
  _git(repository, 'add', path)
  _git(repository, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', message)
  return _git(repository, 'rev-parse', 'HEAD').strip()


def test_ground_truth_blames_the_commit_that_wrote_the_bad_line(tmp_path):
  _git(tmp_path, 'init', '-q')
  path = 'opendbc/safety/modes/toyota.h'
  good = 'static int limit(int x) {\n  return x > 100;\n}\n'
  bad = 'static int limit(int x) {\n  return x > 1000;\n}\n'

  _commit_file(tmp_path, path, good, 'create file')
  introducing = _commit_file(tmp_path, path, bad, 'raise limit')
  fix = _commit_file(tmp_path, path, good, 'fix limit')

  truth = ground_truth_for_fix(tmp_path, fix, [path])
  assert truth.files == [path]
  assert truth.functions == {(path, 'limit')}
  assert truth.introducing_commits == {introducing}


def test_ground_truth_has_no_commit_answer_for_pure_additions(tmp_path):
  _git(tmp_path, 'init', '-q')
  path = 'opendbc/safety/modes/nissan.h'
  _commit_file(tmp_path, path, 'static int tx(int t) {\n  return 1;\n}\n', 'create')
  _commit_file(tmp_path, path, 'static int tx(int t) {\n  return 1;\n}\nstatic int other(void) {\n  return 0;\n}\n', 'add other')
  fix = _commit_file(tmp_path, path, 'static int tx(int t) {\n  if (t > 9) { return 0; }\n  return 1;\n}\n'
                                     'static int other(void) {\n  return 0;\n}\n', 'add missing check')

  truth = ground_truth_for_fix(tmp_path, fix, [path])
  assert (path, 'tx') in truth.functions
  assert truth.introducing_commits == set()
  assert 'only adds code' in truth.commit_answer_note
