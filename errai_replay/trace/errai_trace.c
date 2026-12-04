// Basic-block coverage for one test at a time.
//
// When code is compiled with -fsanitize-coverage=trace-pc, GCC inserts a call to
// __sanitizer_cov_trace_pc() at the start of every basic block (every straight
// run of code between branches). Our hook records where it was called from, so
// after a test we know exactly which blocks, and therefore which lines and which
// functions, that test executed.
//
// Python calls errai_trace_reset() before each test and errai_trace_copy() after it.
// This file itself is compiled without the flag, or the hook would call itself.

#include <stdint.h>

// A few thousand blocks in the safety library; 65536 slots keeps the table sparse.
#define TRACE_SLOT_COUNT 65536u

static uintptr_t visited_blocks[TRACE_SLOT_COUNT];

void __sanitizer_cov_trace_pc(void);
void errai_trace_reset(void);
uint32_t errai_trace_copy(uintptr_t *destination, uint32_t capacity);

void __sanitizer_cov_trace_pc(void) {
  // The return address identifies the call site, i.e. the block that just started.
  uintptr_t block_address = (uintptr_t)__builtin_return_address(0);
  // Code addresses are not uniformly spread in their low bits; drop a few before hashing.
  uint32_t slot = (uint32_t)((block_address >> 2) % TRACE_SLOT_COUNT);
  for (uint32_t probes = 0u; probes < TRACE_SLOT_COUNT; probes++) {
    if (visited_blocks[slot] == block_address) {
      return;  // already recorded for this test
    }
    if (visited_blocks[slot] == 0u) {
      visited_blocks[slot] = block_address;
      return;
    }
    slot = (slot + 1u) % TRACE_SLOT_COUNT;
  }
  // Table full: cannot happen at this library's size; dropping is safe.
}

void errai_trace_reset(void) {
  for (uint32_t slot = 0u; slot < TRACE_SLOT_COUNT; slot++) {
    visited_blocks[slot] = 0u;
  }
}

// Copies the recorded addresses into `destination` and returns how many were written.
uint32_t errai_trace_copy(uintptr_t *destination, uint32_t capacity) {
  uint32_t written = 0u;
  for (uint32_t slot = 0u; (slot < TRACE_SLOT_COUNT) && (written < capacity); slot++) {
    if (visited_blocks[slot] != 0u) {
      destination[written] = visited_blocks[slot];
      written++;
    }
  }
  return written;
}
