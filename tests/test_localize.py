"""The ranking maths, checked against small hand-worked examples."""
import math

from errai_replay.localize import confidence_from_ranking, localise, newly_failing_tests, ochiai, pessimistic_rank, SuspiciousFile

TOYOTA = 'opendbc/safety/modes/toyota.h'
SHARED = 'opendbc/safety/safety.h'
HARNESS = 'opendbc/safety/tests/libsafety/safety.c'

# Block addresses standing in for compiled code. toyota_rx_hook has two blocks:
# its common path (line 10) and a branch (line 14).
BLOCK_LOCATIONS = {
  100: {'function': 'toyota_rx_hook', 'source_file': TOYOTA, 'line': 10},
  101: {'function': 'toyota_rx_hook', 'source_file': TOYOTA, 'line': 14},
  200: {'function': 'toyota_tx_hook', 'source_file': TOYOTA, 'line': 30},
  300: {'function': 'safety_rx_hook', 'source_file': SHARED, 'line': 50},
  400: {'function': 'set_controls_allowed', 'source_file': HARNESS, 'line': 5},
}


def test_ochiai_matches_hand_calculation():
  # 2 of 2 failing tests ran it, 2 passing tests ran it: 2 / sqrt(2 * 4)
  assert math.isclose(ochiai(failed_and_ran=2, passed_and_ran=2, total_failing=2), 2 / math.sqrt(8))


def test_ochiai_is_one_only_for_perfect_separation():
  assert ochiai(failed_and_ran=3, passed_and_ran=0, total_failing=3) == 1.0
  assert ochiai(failed_and_ran=3, passed_and_ran=1, total_failing=3) < 1.0


def test_ochiai_is_zero_when_no_failing_test_ran_it():
  assert ochiai(failed_and_ran=0, passed_and_ran=50, total_failing=4) == 0.0


def test_known_failures_are_ignored():
  outcomes = {
    'test_a': {'outcome': 'failed'},
    'test_b': {'outcome': 'error'},
    'test_c': {'outcome': 'passed'},
  }
  assert newly_failing_tests(outcomes, known_failures={'test_b'}) == ['test_a']


def test_function_run_only_by_the_failing_test_ranks_first():
  outcomes = {
    'test_toyota.rx_bad': {'outcome': 'failed', 'blocks': [100, 300, 400]},
    'test_toyota.tx_ok': {'outcome': 'passed', 'blocks': [200, 300, 400]},
    'test_honda.rx_ok': {'outcome': 'passed', 'blocks': [300, 400]},
  }
  result = localise(outcomes, known_failures=set(), block_locations=BLOCK_LOCATIONS, granularity='function')

  assert result.failing_tests == ['test_toyota.rx_bad']
  assert result.functions[0].name == 'toyota_rx_hook'
  assert result.functions[0].score == 1.0
  assert result.files[0].source_file == TOYOTA
  assert result.files[0].top_function == 'toyota_rx_hook'


def test_test_harness_code_is_never_blamed():
  outcomes = {'test_x': {'outcome': 'failed', 'blocks': [400]}}
  result = localise(outcomes, known_failures=set(), block_locations=BLOCK_LOCATIONS, granularity='line')
  assert all(function.source_file != HARNESS for function in result.functions)


def test_skipped_tests_do_not_count_as_passing():
  outcomes = {
    'test_fail': {'outcome': 'failed', 'blocks': [100]},
    'test_skip': {'outcome': 'skipped', 'blocks': [100]},
  }
  result = localise(outcomes, known_failures=set(), block_locations=BLOCK_LOCATIONS, granularity='function')
  assert result.functions[0].passed_and_ran == 0
  assert result.passing_test_count == 0


def test_line_level_separates_functions_that_always_run_together():
  # Both functions run in every test, so at function level they tie. Only the
  # failing test takes toyota_rx_hook's branch on line 14, so at line level it wins.
  outcomes = {
    'test_fail': {'outcome': 'failed', 'blocks': [100, 101, 300]},
    'test_pass_1': {'outcome': 'passed', 'blocks': [100, 300]},
    'test_pass_2': {'outcome': 'passed', 'blocks': [100, 300]},
  }
  by_function = localise(outcomes, set(), BLOCK_LOCATIONS, granularity='function')
  by_line = localise(outcomes, set(), BLOCK_LOCATIONS, granularity='line')

  assert by_function.functions[0].score == by_function.functions[1].score
  assert by_line.functions[0].name == 'toyota_rx_hook'
  assert by_line.functions[0].best_line == 14
  assert by_line.functions[0].score == 1.0
  assert by_line.functions[1].score < 1.0


def test_unknown_granularity_is_rejected():
  try:
    localise({}, set(), BLOCK_LOCATIONS, granularity='file')
  except ValueError:
    return
  raise AssertionError('expected ValueError')


def test_ties_are_ranked_pessimistically():
  # Answer at position 1 shares the top score with two others, so it counts as 3rd.
  assert pessimistic_rank([0.9, 0.9, 0.9, 0.2], position_of_answer=1) == 3
  assert pessimistic_rank([0.9, 0.5, 0.2], position_of_answer=1) == 2


def test_confidence_is_low_when_the_top_two_files_tie():
  tied = [SuspiciousFile('a.h', 0.8, 'f'), SuspiciousFile('b.h', 0.8, 'g')]
  clear = [SuspiciousFile('a.h', 0.8, 'f'), SuspiciousFile('b.h', 0.2, 'g')]
  assert confidence_from_ranking(tied) == 0.4
  assert confidence_from_ranking(clear) > confidence_from_ranking(tied)


def test_confidence_is_zero_with_no_evidence():
  assert confidence_from_ranking([]) == 0.0
  assert confidence_from_ranking([SuspiciousFile('a.h', 0.0, 'f')]) == 0.0


def test_tied_lines_report_the_earliest_line_every_time():
  # Lines 10 and 14 run in exactly the same tests, so they tie; the earliest is reported.
  outcomes = {
    'test_fail': {'outcome': 'failed', 'blocks': [101, 100]},
    'test_pass': {'outcome': 'passed', 'blocks': [300]},
  }
  for _ in range(20):
    result = localise(outcomes, set(), BLOCK_LOCATIONS, granularity='line')
    assert result.functions[0].best_line == 10
