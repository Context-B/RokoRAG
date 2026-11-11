# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Run RokoRAG's test suites from any working directory using the current interpreter."""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pattern', default='test*.py', help='Test filename pattern')
    args = parser.parse_args()
    result = subprocess.run([sys.executable, '-m', 'unittest', 'discover',
                             '-s', 'tests', '-p', args.pattern, '-v'], cwd=ROOT)
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
