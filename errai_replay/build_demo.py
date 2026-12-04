"""Put the latest results next to the demo page.

  python -m errai_replay.build_demo --results results --output demo

The page (demo/index.html) loads bugs.json and summary.json from its own folder.
"""
import argparse
import shutil
from pathlib import Path


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument('--results', type=Path, required=True)
  parser.add_argument('--output', type=Path, required=True)
  arguments = parser.parse_args()
  for name in ('bugs.json', 'summary.json', 'injected.json'):
    if (arguments.results / name).exists():   # injected.json is optional
      shutil.copyfile(arguments.results / name, arguments.output / name)
  print(f'copied results into {arguments.output}')


if __name__ == '__main__':
  main()
