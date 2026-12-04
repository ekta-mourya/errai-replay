"""The C tracer, compiled into a tiny library and driven from Python like the real suite.

Block addresses are hard to predict by hand, so these tests check them through
the same addr2line lookup the real pipeline uses (traced_build.code_locations).
"""
import ctypes
import subprocess
from pathlib import Path

from errai_replay.traced_build import TRACE_SOURCE, code_locations

TOY_SOURCE = """\
int toy_add(int a, int b) {
  return a + b;
}
int toy_clamp(int a) {
  if (a > 10) {
    return 10;
  }
  return a;
}
int toy_unused(void) {
  return 7;
}
"""


def build_toy_library(directory: Path) -> Path:
  toy_source = directory / 'toy.c'
  toy_source.write_text(TOY_SOURCE)
  library = directory / 'libtoy.so'
  subprocess.run(['gcc', '-c', '-fPIC', '-O0', '-g', '-fsanitize-coverage=trace-pc', str(toy_source), '-o', str(directory / 'toy.o')], check=True)
  subprocess.run(['gcc', '-c', '-fPIC', '-O0', str(TRACE_SOURCE), '-o', str(directory / 'trace.o')], check=True)
  subprocess.run(['gcc', '-shared', '-Wl,-Bsymbolic', str(directory / 'toy.o'), str(directory / 'trace.o'), '-o', str(library)], check=True)
  return library


def library_base(library, library_path: Path) -> int:
  runtime_address = ctypes.cast(library.errai_trace_reset, ctypes.c_void_p).value
  nm_output = subprocess.run(['nm', '--defined-only', str(library_path)], capture_output=True, text=True, check=True).stdout
  file_offset = [int(line.split()[0], 16) for line in nm_output.splitlines() if line.endswith(' errai_trace_reset')][0]
  return runtime_address - file_offset


def visited_lines(library, library_path: Path, checkout: Path) -> set[tuple[str, int]]:
  """(function, line) for every block recorded since the last reset."""
  buffer = (ctypes.c_size_t * 256)()
  library.errai_trace_copy.restype = ctypes.c_uint32
  count = library.errai_trace_copy(buffer, 256)
  base = library_base(library, library_path)
  offsets = {buffer[index] - base for index in range(count)}
  locations = code_locations(library_path, checkout, offsets)
  return {(location.function, location.line) for location in locations.values()}


def test_tracer_records_the_blocks_that_ran(tmp_path):
  library_path = build_toy_library(tmp_path)
  library = ctypes.CDLL(str(library_path))

  library.errai_trace_reset()
  assert library.toy_clamp(3) == 3
  lines = visited_lines(library, library_path, tmp_path)
  functions = {function for function, line in lines}

  assert functions == {'toy_clamp'}
  assert ('toy_clamp', 6) not in lines   # line 6, "return 10;", is the branch not taken


def test_taking_the_branch_records_its_line(tmp_path):
  library_path = build_toy_library(tmp_path)
  library = ctypes.CDLL(str(library_path))

  library.errai_trace_reset()
  assert library.toy_clamp(50) == 10
  assert ('toy_clamp', 6) in visited_lines(library, library_path, tmp_path)


def test_reset_starts_a_fresh_record_for_the_next_test(tmp_path):
  library_path = build_toy_library(tmp_path)
  library = ctypes.CDLL(str(library_path))

  library.toy_clamp(50)
  library.errai_trace_reset()
  library.toy_unused()
  assert {function for function, line in visited_lines(library, library_path, tmp_path)} == {'toy_unused'}
