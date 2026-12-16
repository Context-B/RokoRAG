"""Check the progress snapshots consumed by the first-index wizard.

Pytest drives the worker and supervisor against temporary files and simulated
model providers. No model, network access or inference hardware is required.
"""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fastembed_service import download_worker, downloads


@pytest.mark.parametrize('provider', ['hub', 'archive'])
def test_progress_during_loading(tmp_path, monkeypatch, provider):
    """GIVEN a local model download WHEN transfer finishes before loading
    THEN the wizard sees preparation and elapsed time before the readiness test.
    """
    name = 'example/model'
    manager = Mock()
    manager.cache_root = tmp_path
    manager.get_model.return_value.downloaded = False
    supervisor = downloads.Downloads(manager)
    # Drive the worker synchronously so each phase can be inspected before publication.
    monkeypatch.setattr(downloads, 'Thread', Mock())
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(downloads, 'monotonic', clock)
    monkeypatch.setattr(download_worker, 'monotonic', clock)
    supervisor.start(name)
    stage = supervisor.jobs[name]['stage']
    stage.mkdir()

    def snapshot(**kwargs):
        """Simulate a Hub estimate being reached before the provider returns the snapshot."""
        bar = kwargs['tqdm_class'](desc='Downloading bytes', total=100)
        bar.update(100)
        assert supervisor.status(name)['state'] == 'downloading'
        bar.close()
        return str(stage)

    class Provider:
        """Simulate the FastEmbed file acquisition boundary for both download formats."""

        @classmethod
        def download_model(cls, model):
            """Return a staging path after the worker has reported receipt of the files."""
            if provider == 'hub':
                assert management.snapshot_download() == str(stage)
            else:
                with management.tqdm(unit='iB', total=100) as bar:
                    bar.update(100)
            assert supervisor.status(model)['step'] == 'files'
            return stage

    management = SimpleNamespace(snapshot_download=snapshot, ModelManagement=Provider)
    monkeypatch.setitem(sys.modules, 'fastembed.common', SimpleNamespace(model_management=management))

    def load(model, progress):
        """Exercise each provider's completion signal, then simulate slow model loading."""
        assert Provider.download_model(model) == stage
        assert supervisor.status(model)['step'] == 'loading'
        clock.return_value += 625
        supervisor.start(model)
        assert supervisor.status(model)['elapsed_seconds'] == 625
        assert supervisor.status(model)['step_seconds'] == 625
        progress('metadata')
        assert supervisor.status(model)['state'] == 'verifying'
        assert supervisor.status(model)['step_seconds'] == 0

    monkeypatch.setitem(sys.modules, 'fastembed_service.model_manager',
                        SimpleNamespace(ModelManager=lambda root: SimpleNamespace(download_model=load)))
    download_worker.run(stage, name)
