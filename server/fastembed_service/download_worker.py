"""Run a single wizard transfer in an interruptible child process.

run() receives an isolated cache root and catalog name. It records provider
transfer counters on disk and delegates verification to the normal downloader.
"""
from functools import partial
import json
from pathlib import Path
import sys
from threading import Lock
from time import monotonic


def run(stage, name):
    """Write atomic snapshots for the supervisor while downloading and verifying one model."""
    from fastembed.common import model_management
    from tqdm.auto import tqdm
    from fastembed_service.model_manager import ModelManager

    lock = Lock()
    last_write = 0.0

    def publish(state, received=None, total=None, force=False):
        """Throttle filesystem updates while always exposing phase transitions."""
        nonlocal last_write
        with lock:
            now = monotonic()
            if not force and now - last_write < 0.25:
                return
            temp = stage / 'progress.tmp'
            temp.write_text(json.dumps(dict(state=state, received=received, total=total)))
            temp.replace(stage / 'progress.json')
            last_write = now

    class TransferBar(tqdm):
        """Capture HTTP archive bytes and Hub aggregate network bytes, excluding file counts."""

        def __init__(self, *args, **kwargs):
            self.archive = kwargs.get('unit') == 'iB'
            self.transfer = self.archive or kwargs.get('desc') == 'Downloading bytes'
            if self.transfer:
                kwargs.update(disable=False, file=sink)
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            result = super().update(n)
            if self.transfer and n:
                # Hub transfer totals are estimates under compression/deduplication.
                publish('downloading', int(self.n), self.total or None if self.archive else None)
            return result

    import os
    with open(os.devnull, 'w') as sink:
        # Only the child uses these hooks. Other downloads in the service keep their own counters.
        model_management.tqdm = TransferBar
        model_management.snapshot_download = partial(model_management.snapshot_download, tqdm_class=TransferBar)
        ModelManager(str(stage)).download_model(name, verifying=lambda: publish('verifying', force=True))


if __name__ == '__main__':
    root = Path(sys.argv[1])
    try:
        run(root, sys.argv[2])
    except Exception as exc:
        (root / 'error.txt').write_text(str(exc))
        raise
