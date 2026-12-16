"""Run a single wizard transfer in an interruptible child process.

run() receives an isolated cache root and catalog name. It records provider
transfer counters on disk and delegates verification to the normal downloader.
"""
import json
from pathlib import Path
import sys
from threading import Lock
from time import monotonic


def run(stage, name):
    """Download a catalog name into a staging Path and publish progress there.

    Provider hooks are process-wide and must run only in the isolated worker.
    """
    from fastembed.common import model_management
    from tqdm.auto import tqdm
    from fastembed_service.model_manager import ModelManager

    lock = Lock()
    last_write = 0.0

    def publish(state, received=None, total=None, force=False, step=None):
        """Throttle filesystem updates while always exposing phase transitions."""
        nonlocal last_write
        with lock:
            now = monotonic()
            # Bound disk writes during fast transfers while keeping the
            # once-per-second wizard poll current. Phase changes bypass this.
            if not force and now - last_write < 0.25:
                return
            temp = stage / 'progress.tmp'
            snapshot = dict(state=state, received=received, total=total)
            if step:
                snapshot.update(step=step, step_started=now)
            temp.write_text(json.dumps(snapshot))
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
            """Forward a byte delta to tqdm and report progress without guessing Hub totals."""
            result = super().update(n)
            if self.archive and self.total and self.n >= self.total:
                # The archive still needs extraction and initialization after its last byte.
                publish('preparing', force=True, step='files')
            elif self.transfer and n:
                # Hub transfer totals are estimates under compression/deduplication.
                publish('downloading', int(self.n), self.total or None if self.archive else None)
            return result

    snapshot_download = model_management.snapshot_download

    def download_snapshot(*args, **kwargs):
        """Return the Hub snapshot path and mark the handoff to file checks and loading."""
        # Hub byte totals are estimates. Only a successful return confirms
        # that all files are available, including on a local cache hit.
        kwargs['tqdm_class'] = TransferBar
        path = snapshot_download(*args, **kwargs)
        publish('preparing', force=True, step='files')
        return path

    # FastEmbed 0.8 finishes its file checks inside this class method, then
    # initializes ONNX before TextEmbedding returns. Preserve the actual
    # subclass so each model keeps its own provider and cache behaviour.
    download_files = model_management.ModelManagement.download_model.__func__

    @classmethod
    def download_and_report(cls, *args, **kwargs):
        """Return the provider's model directory and announce the start of runtime loading."""
        directory = download_files(cls, *args, **kwargs)
        publish('preparing', force=True, step='loading')
        return directory

    import os
    with open(os.devnull, 'w') as sink:
        # Only the child uses these hooks. Other downloads in the service keep their own counters.
        model_management.tqdm = TransferBar
        model_management.snapshot_download = download_snapshot
        model_management.ModelManagement.download_model = download_and_report
        ModelManager(str(stage)).download_model(name, progress=lambda step: publish('verifying', force=True, step=step))


if __name__ == '__main__':
    root = Path(sys.argv[1])
    try:
        run(root, sys.argv[2])
    except Exception as exc:
        (root / 'error.txt').write_text(str(exc))
        raise
