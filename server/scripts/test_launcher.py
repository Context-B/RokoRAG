"""Run the build's Linux launcher checks without building release images."""
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from build.scripts.build_release import Docker, catalog, test_launcher


def main():
    with tempfile.TemporaryDirectory(prefix='rokorag-launcher-test-') as directory:
        test_launcher(ROOT, Docker(['docker']), catalog(ROOT),
                      output_directory=Path(directory)/'launcher-tests')


if __name__ == '__main__':
    main()
