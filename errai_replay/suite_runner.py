"""Run opendbc's safety test suite and record, for every test, its outcome and
which basic blocks of C code it executed.

This file runs as its own process, from inside an opendbc checkout:

  python suite_runner.py --library libsafety_traced.so --output run.json.gz

It is deliberately standalone (only the standard library and cffi), because it
is imported alongside whichever historical version of opendbc is checked out.

How the tests are pointed at our traced library: every version of the opendbc
harness loads the compiled safety code through `cffi.FFI.dlopen`. We replace
that one method so it always opens our library instead. The tests are not
edited in any way.
"""
import argparse
import ctypes
import gzip
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

import cffi

MAX_BLOCKS_PER_TEST = 65536


class TraceReader:
  """Talks to errai_trace.c inside the loaded library."""

  def __init__(self, library_path: Path):
    # Loading the same file again returns the same in-memory library cffi has,
    # so these calls see the same trace table the tests are filling.
    self.library = ctypes.CDLL(str(library_path))
    self.library.errai_trace_copy.restype = ctypes.c_uint32
    self.library.errai_trace_copy.argtypes = [ctypes.POINTER(ctypes.c_size_t), ctypes.c_uint32]
    self.buffer = (ctypes.c_size_t * MAX_BLOCKS_PER_TEST)()
    self.load_address = self._find_load_address(library_path)

  def _find_load_address(self, library_path: Path) -> int:
    """Where the library sits in memory: runtime address of a known symbol minus its file offset."""
    runtime_address = ctypes.cast(self.library.errai_trace_reset, ctypes.c_void_p).value
    nm_output = subprocess.run(['nm', '--defined-only', str(library_path)], capture_output=True, text=True, check=True).stdout
    for line in nm_output.splitlines():
      if line.endswith(' errai_trace_reset'):
        return runtime_address - int(line.split()[0], 16)
    raise RuntimeError('errai_trace_reset not found in library')

  def reset(self) -> None:
    self.library.errai_trace_reset()

  def visited_offsets(self) -> list[int]:
    count = self.library.errai_trace_copy(self.buffer, MAX_BLOCKS_PER_TEST)
    return sorted(self.buffer[index] - self.load_address for index in range(count))


class RecordingResult(unittest.TestResult):
  """Standard unittest result that also stores per-test coverage."""

  def __init__(self, trace_reader: TraceReader, record_coverage: bool):
    super().__init__()
    self.trace_reader = trace_reader
    self.record_coverage = record_coverage
    self.records = {}

  def startTest(self, test):
    super().startTest(test)
    self.trace_reader.reset()
    self.records[test.id()] = {'outcome': 'passed', 'message': ''}

  def stopTest(self, test):
    self.records[test.id()]['blocks'] = self.trace_reader.visited_offsets() if self.record_coverage else []
    super().stopTest(test)

  def _record_for(self, test) -> dict:
    # Errors in setUpClass and class-level skips arrive without startTest().
    return self.records.setdefault(test.id(), {'outcome': 'passed', 'message': '', 'blocks': []})

  def _mark(self, test, outcome, error_info):
    record = self._record_for(test)
    record['outcome'] = outcome
    # Keep only the last lines of the traceback: the assertion and its message.
    record['message'] = self._exc_info_to_string(error_info, test).strip().splitlines()[-1][:300]

  def addFailure(self, test, err):
    super().addFailure(test, err)
    self._mark(test, 'failed', err)

  def addError(self, test, err):
    super().addError(test, err)
    self._mark(test, 'error', err)

  def addSkip(self, test, reason):
    super().addSkip(test, reason)
    self._record_for(test)['outcome'] = 'skipped'


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument('--library', type=Path, required=True)
  parser.add_argument('--output', type=Path, required=True)
  parser.add_argument('--tests-directory', type=Path, default=Path('.'))
  parser.add_argument('--outcomes-only', action='store_true', help='skip coverage; only pass/fail is needed')
  arguments = parser.parse_args()

  traced_library = str(arguments.library.resolve())
  original_dlopen = cffi.FFI.dlopen

  def open_traced_library_instead(ffi, _requested_path, *rest):
    return original_dlopen(ffi, traced_library, *rest)

  cffi.FFI.dlopen = open_traced_library_instead

  trace_reader = TraceReader(arguments.library.resolve())
  started = time.time()
  suite = unittest.defaultTestLoader.discover(str(arguments.tests_directory), pattern='test_*.py')
  result = RecordingResult(trace_reader, record_coverage=not arguments.outcomes_only)
  suite.run(result)

  # Coverage for ~4,000 tests is tens of MB as JSON; gzip keeps it to a few.
  with gzip.open(arguments.output, 'wt') as output_file:
    json.dump({'seconds': round(time.time() - started, 2), 'tests': result.records}, output_file)
  print(f'ran {result.testsRun} tests in {time.time() - started:.1f}s', file=sys.stderr)


if __name__ == '__main__':
  main()
