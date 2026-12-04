"""Compile opendbc's safety library with basic-block tracing switched on.

opendbc's own test harness compiles `opendbc/safety/tests/libsafety/safety.c`
(which #includes all the safety code) into a shared library and loads it with
cffi. We compile the same file the same way, add -fsanitize-coverage=trace-pc,
and link in errai_trace.c. The test suite is then pointed at our library
(see suite_runner.py), so the tests themselves are untouched.

After a run, `code_locations` turns the recorded block addresses into
source file, line and function, using the debug information (-g) in the library.
"""
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

TRACE_SOURCE = Path(__file__).parent / 'trace' / 'errai_trace.c'
HARNESS_SOURCE = 'opendbc/safety/tests/libsafety/safety.c'

# The flags opendbc uses for its test build (see libsafety_py.py / SConscript).
OPENDBC_TEST_CFLAGS = [
  '-Wall', '-Wextra', '-Werror', '-nostdlib', '-fno-builtin', '-std=gnu11', '-Wfatal-errors',
  '-Wno-pointer-to-int-cast', '-g', '-O0', '-fno-omit-frame-pointer', '-fPIC',
]


@dataclass(frozen=True)
class TracedFunction:
  name: str
  source_file: str  # relative to the checkout, e.g. opendbc/safety/modes/toyota.h
  library_offset: int


class BuildFailed(Exception):
  pass


def _uses_debug_build_flag(checkout: Path) -> bool:
  """Newer opendbc builds tests with -DALLOW_DEBUG; older ones did not. Match the checkout."""
  harness_loader = checkout / 'opendbc/safety/tests/libsafety/libsafety_py.py'
  return '-DALLOW_DEBUG' in harness_loader.read_text()


def _compile(arguments: list[str]) -> None:
  completed = subprocess.run(arguments, capture_output=True, text=True)
  if completed.returncode != 0:
    raise BuildFailed(completed.stderr[-4000:])


def build_traced_library(checkout: Path, output_directory: Path) -> Path:
  output_directory.mkdir(parents=True, exist_ok=True)
  harness_object = output_directory / 'safety.o'
  trace_object = output_directory / 'errai_trace.o'
  library = output_directory / 'libsafety_traced.so'

  safety_flags = list(OPENDBC_TEST_CFLAGS)
  if _uses_debug_build_flag(checkout):
    safety_flags.append('-DALLOW_DEBUG')

  # Newer checkouts include headers by full path ("opendbc/safety/can.h"); older
  # ones (2025, SCons era) include them by bare name ("can.h", "fake_stm.h").
  include_directories = ['-I', str(checkout),
                         '-I', str(checkout / 'opendbc/safety'),
                         '-I', str(checkout / 'opendbc/safety/board')]
  _compile(['gcc', *safety_flags, '-fsanitize-coverage=trace-pc', *include_directories,
            '-c', str(checkout / HARNESS_SOURCE), '-o', str(harness_object)])
  _compile(['gcc', *OPENDBC_TEST_CFLAGS, '-c', str(TRACE_SOURCE), '-o', str(trace_object)])
  # -Bsymbolic: calls from the safety code to the hook must bind to the hook in this
  # library. Without it the dynamic linker may pick another copy already loaded in the
  # process (glibc, for example, ships an empty profiling hook), and nothing is recorded.
  _compile(['gcc', '-shared', '-Wl,-Bsymbolic', str(harness_object), str(trace_object), '-o', str(library)])
  return library


# `nm -l` prints:  0000000000012a40 T toyota_rx_hook	/abs/path/opendbc/safety/modes/toyota.h:62
_NM_LINE = re.compile(r'^([0-9a-f]+) [TtWw] (\S+)\s+(\S+):\d+$')


def traced_functions(library: Path, checkout: Path) -> list[TracedFunction]:
  """Every function in the library, with the source file it was defined in."""
  output = subprocess.run(['nm', '--defined-only', '--line-numbers', str(library)],
                          capture_output=True, text=True, check=True).stdout
  checkout_prefix = str(checkout.resolve()) + '/'
  functions = []
  for line in output.splitlines():
    match = _NM_LINE.match(line)
    if match is None:
      continue
    source_path = match.group(3)
    if not source_path.startswith(checkout_prefix):
      continue  # compiler runtime or our own trace code
    functions.append(TracedFunction(name=match.group(2),
                                    source_file=source_path[len(checkout_prefix):],
                                    library_offset=int(match.group(1), 16)))
  return functions


@dataclass(frozen=True)
class CodeLocation:
  source_file: str  # relative to the checkout
  line: int
  function: str


def code_locations(library: Path, checkout: Path, block_offsets: set[int]) -> dict[int, CodeLocation]:
  """Source file, line and function for each recorded block address.

  The recorded address is a return address: the instruction *after* the call to
  the hook. Looking up address - 1 lands inside the call itself, which belongs to
  the block's own line. Blocks outside the checkout (none expected) are dropped.
  """
  ordered_offsets = sorted(block_offsets)
  if not ordered_offsets:
    return {}
  addresses_text = '\n'.join(format(offset - 1, 'x') for offset in ordered_offsets)
  output = subprocess.run(['addr2line', '--functions', '--exe', str(library)], input=addresses_text,
                          capture_output=True, text=True, check=True).stdout.splitlines()
  checkout_prefix = str(checkout.resolve()) + '/'
  locations = {}
  # addr2line prints two lines per address: the function name, then "path:line".
  for index, offset in enumerate(ordered_offsets):
    function_name = output[2 * index]
    path_and_line = output[2 * index + 1].split(' ')[0]   # drop "(discriminator N)"
    path = path_and_line.rsplit(':', 1)[0]
    line_text = path_and_line.rsplit(':', 1)[1]
    if not path.startswith(checkout_prefix) or not line_text.isdigit():
      continue
    locations[offset] = CodeLocation(source_file=path[len(checkout_prefix):], line=int(line_text), function=function_name)
  return locations
