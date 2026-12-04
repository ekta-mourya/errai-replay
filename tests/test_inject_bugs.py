"""The bug injector finds the right operators and changes exactly one of them."""
from errai_replay.inject_bugs import apply_injection, operator_sites

SOURCE = """\
#define LIMIT(x) ((x) > 10)

static bool torque_ok(int torque, bool engaged) {
  if ((torque <= 1500) && engaged) {
    return true;
  }
  return false;
}
"""


def test_finds_operators_inside_functions_only():
  sites = operator_sites('opendbc/safety/modes/demo.h', SOURCE)
  found = sorted((site['original'], site['line']) for site in sites)
  # The '>' inside the macro on line 1 is not a function body, so it is skipped.
  assert found == [('&&', 4), ('<=', 4)]
  assert all(site['function'] == 'torque_ok' for site in sites)


def test_replacement_flips_the_operator():
  sites = {site['original']: site for site in operator_sites('opendbc/safety/modes/demo.h', SOURCE)}
  assert sites['<=']['replacement'] == '<'
  assert sites['&&']['replacement'] == '||'


def test_apply_changes_only_that_operator(tmp_path):
  path = 'opendbc/safety/modes/demo.h'
  (tmp_path / 'opendbc/safety/modes').mkdir(parents=True)
  (tmp_path / path).write_text(SOURCE)
  site = [site for site in operator_sites(path, SOURCE) if site['original'] == '<='][0]

  apply_injection(tmp_path, site)

  changed = (tmp_path / path).read_text()
  assert 'torque < 1500' in changed
  assert changed.replace('torque < 1500', 'torque <= 1500') == SOURCE
