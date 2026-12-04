"""Find where each C function starts and ends in a source file.

We need this in two places:
  * to turn "the fix changed lines 120-124 of toyota.h" into
    "the fix changed toyota_rx_hook", which is our ground truth, and
  * to turn "commit X changed lines 40-52 of ford.h" into
    "commit X touched ford_tx_hook", so commits can be ranked.

tree-sitter gives us a real C parse, so macros and comments between
functions do not confuse the line ranges.
"""
from dataclasses import dataclass

import tree_sitter
import tree_sitter_c

_C_PARSER = tree_sitter.Parser(tree_sitter.Language(tree_sitter_c.language()))


@dataclass(frozen=True)
class FunctionSpan:
  name: str
  first_line: int  # 1-based, inclusive
  last_line: int   # 1-based, inclusive

  def contains(self, line_number: int) -> bool:
    return self.first_line <= line_number <= self.last_line


def _function_name(definition_node) -> str | None:
  """Walk down the declarator chain (pointers, parentheses) to the identifier."""
  declarator = definition_node.child_by_field_name('declarator')
  while declarator is not None:
    if declarator.type == 'identifier':
      return declarator.text.decode()
    declarator = declarator.child_by_field_name('declarator')
  return None


def function_spans(source_code: str) -> list[FunctionSpan]:
  """Every function definition in the file, in source order."""
  tree = _C_PARSER.parse(source_code.encode())
  spans = []
  nodes_to_visit = [tree.root_node]
  while nodes_to_visit:
    node = nodes_to_visit.pop()
    if node.type == 'function_definition':
      name = _function_name(node)
      if name is not None:
        spans.append(FunctionSpan(name, node.start_point.row + 1, node.end_point.row + 1))
      continue  # C has no nested functions
    # Definitions can sit inside #ifdef blocks, so look through every node.
    nodes_to_visit.extend(node.children)
  return sorted(spans, key=lambda span: span.first_line)


def functions_touching_lines(source_code: str, line_numbers: set[int]) -> set[str]:
  """Names of the functions that contain at least one of the given lines."""
  touched = set()
  for span in function_spans(source_code):
    if any(span.contains(line_number) for line_number in line_numbers):
      touched.add(span.name)
  return touched
