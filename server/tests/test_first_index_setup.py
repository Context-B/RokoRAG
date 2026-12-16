"""Verify first-install Console behavior with disposable substitutes for external services.

Pytest exercises both embedding branches, permission boundaries, and retry
outcomes. The database test uses a dedicated empty PostgreSQL database when
PIPELINE_TEST_DATABASE_URL is set; all other cases run without network access.
"""
import os
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.services import first_index_probe as probe
from console import first_index as wizard
from console.services import first_index_state as state
from console.services.oidc_auth_service import Principal
from shared.permissions import INDEXING_ADMIN_ROLE, PIPELINE_ADMIN_ROLE, console_access_allowed


@pytest.mark.parametrize('step', ['location', 'folder'])
def test_storage_wizard_opens_creation_forms(step):
    """GIVEN empty storage WHEN onboarding reaches each storage step THEN the creation fields are available immediately."""
    html = wizard.templates.get_template('admin/first_index.html').render(
        step=step, choices={'source_label': 'Drive D', 'source': 'drive'} if step == 'folder' else {},
        can_edit=True, patterns=['*.pdf'])
    assert 'folder-dialog-host' not in html and 'storage-source-dialog-host' not in html
    if step == 'location':
        assert 'name="display_name"' in html and 'name="source_location"' in html
    else:
        assert 'name="folder_path"' in html and '/admin/folders/tree?source_id=drive' in html
        assert '*.pdf</textarea>' in html
    assert re.search(r'<button id="wizard-primary"[^>]*disabled\s*>', html)

@pytest.mark.parametrize('status', ['waiting', 'downloading', 'preparing', 'verifying', 'stopping', 'stopped', 'failed', 'complete'])
@pytest.mark.parametrize('total', [None, 2000])
def test_download_page_navigation(status, total):
    """GIVEN a transfer snapshot WHEN the wizard renders THEN controls and progress reflect verified state."""
    html = wizard.templates.get_template('admin/first_index.html').render(
        step='download', revision=1, choices={'model_label': wizard.DEFAULT_MODEL}, can_edit=True,
        download=dict(state=status, received=1000, total=total, elapsed_seconds=625, error='Connection lost'))
    for action, enabled in [('continue', status == 'complete'), ('back', status in ('failed', 'complete', 'stopped'))]:
        button = re.search(fr'<button[^>]*value="{action}"[^>]*>', html)
        assert ('disabled ' not in button.group()) == enabled
    active = status in ('waiting', 'downloading', 'preparing', 'verifying')
    assert ('value="stop"' in html) == active
    assert ('can take 15 minutes or longer' in html) == active
    assert ('10 min 25 sec' in html) == active
    if status in ('preparing', 'verifying'):
        assert 'Verifying' in html and ' received</span>' not in html
    assert ('hx-trigger="refreshDownload, every 1s"' in html) == (active or status == 'stopping')
    assert ('Retry download' in html) == (status in ('failed','stopped'))
    assert ('max="2000"' in html) == (status == 'downloading' and total is not None)
    assert ('Connection lost' in html) == (status == 'failed')


@pytest.mark.parametrize('step, label', [
    ('files', 'Verify downloaded files'),
    ('loading', 'Load the model'),
    ('metadata', 'Read the tokenizer'),
    ('embedding', 'Generate one test embedding'),
    ('dimensions', 'Check the embedding dimensions'),
    ('saving', 'Save the verified model'),
])
def test_model_step_progress(step, label):
    """GIVEN a live worker step WHEN the wizard polls THEN highlight it and keep Continue disabled."""
    status = 'preparing' if step in ('files', 'loading') else 'verifying'
    html = wizard.templates.get_template('admin/first_index.html').render(
        step='download', choices={}, can_edit=True,
        download=dict(state=status, step=step, elapsed_seconds=625, step_seconds=72))
    current = html.split('aria-current="step"')[1].split('</li>')[0]
    assert label in current
    assert 'This step: 1 min 12 sec' in html
    assert 'Total time elapsed: 10 min 25 sec' in html
    assert re.search(r'<button[^>]*value="continue"[^>]*disabled', html)


def test_local_model_time_estimate_before_download():
    """GIVEN a local model choice WHEN the selector opens THEN the user sees the verification estimate before starting."""
    html = wizard.templates.get_template('admin/first_index.html').render(
        step='model', choices={'route': 'local_fastembed'}, models=[], can_edit=True)
    assert 'can take 15 minutes or longer after the download finishes' in html


@pytest.mark.parametrize('cloud', [False, True])
def test_model_branch_prepares_a_reviewable_selection(cloud, monkeypatch):
    """GIVEN a new installation WHEN an embedding route is chosen THEN only its model steps run before Docling."""
    choices = {}
    budget = 0 if cloud else 512
    warning = f"Your embedding budget is {budget} MiB. We recommend 2,048 MiB or more for local embedding in production."
    monkeypatch.setenv("ROKORAG_EMBEDDING_MEMORY_WARNING", warning)
    request = Mock()
    with patch.object(wizard, 'read_state', return_value=('embedding', 1, choices)), patch.object(wizard, '_context', return_value={}):
        html = wizard.page(request).body.decode()
    assert warning in html
    route = 'cloud_bifrost' if cloud else 'local_fastembed'
    assert "disabled" not in re.search(fr'<input[^>]*value="{route}"[^>]*>', html).group()
    req = SimpleNamespace(state=SimpleNamespace(audit_context=None))
    with patch.object(wizard, 'ModelSourceStore') as store, patch.object(wizard, '_models') as models, \
         patch.object(wizard.FastEmbedModelService, 'from_environment') as local, \
         patch.object(wizard, 'audit_call', side_effect=lambda ctx, op, name, fn: fn()):
        cloud_model = SimpleNamespace(model_id='deployment', output_vector_size=384, model_name='Cloud model')
        models.return_value = [cloud_model]
        store.return_value.source.return_value = SimpleNamespace(id='provider', local_name='Configured provider', provider='openai')
        local.return_value.get_model.return_value = SimpleNamespace(model_name=wizard.DEFAULT_MODEL, downloaded=False, dimensions=384)
        step = wizard._pipeline('embedding', choices, {'route': route}, req, None)
        if cloud:
            assert step == 'provider'
            step = wizard._pipeline(step, choices, {'provider':'provider'}, req, None)
        assert step == 'model'
        name = 'deployment' if cloud else wizard.DEFAULT_MODEL
        step = wizard._pipeline(step, choices, {'model':name}, req, None)
        if not cloud:
            assert step == 'download' and choices['model'] == name
            with pytest.raises(ValueError, match='before continuing'):
                wizard._pipeline(step, choices, {'action': 'continue'}, req, None)
            local.return_value.start_download.return_value = SimpleNamespace(downloaded=True)
            assert wizard._pipeline(step, choices, {'action': 'download'}, req, None) == 'download'
            local.return_value.download_status.return_value = {'state': 'complete'}
            step = wizard._pipeline(step, choices, {'action': 'continue'}, req, None)
        assert step == 'docling'
        assert choices['dimensions'] == 384 and choices['model'] == name


@pytest.mark.parametrize('step', ['embedding', 'provider', 'model', 'docling', 'review',
                                  'location', 'folder', 'schedule', 'index'])
def test_navigation_uses_primary_action_for_implicit_submit(step):
    """GIVEN a wizard page WHEN navigating its actions THEN tab order follows layout and Enter submits the primary answer."""
    choices = {'route': 'cloud_bifrost', 'enrichments': {}}
    html = wizard.templates.get_template('admin/first_index.html').render(
        step=step, revision=1, choices=choices, can_edit=True, job={'status': 'failed'})
    navigation = html.split('<fieldset id="wizard-navigation"', 1)[1].split('</fieldset>', 1)[0]
    assert navigation.count('type="submit"') == 1
    primary = navigation.index('type="submit"')
    assert navigation.index('ml-auto') < primary
    if step == 'embedding':
        assert '>Back</button>' not in navigation
    else:
        assert navigation.index('>Back</button>') < navigation.index('ml-auto')
    if step in ('schedule', 'index'):
        assert navigation.index('ml-auto') < navigation.index('>Skip for now</button>') < primary
    if step == 'index':
        assert 'Start index and continue' in navigation


@pytest.mark.parametrize('bad_stage', ['parser', 'embedding', None])
def test_probe_requires_expected_text_and_dimensions(bad_stage):
    """GIVEN the bundled fixture WHEN parsing or embedding is invalid THEN setup reports that stage before granting readiness."""
    expected = Path(probe.__file__).with_suffix('.md').read_text().strip()
    profile = {'route_type':'local_fastembed', 'model_reference':'local', 'vector_dimensions':2,
               'preparation':{'preparation_id':'revision'}}
    with patch.object(probe, '_publish_stage') as progress, patch.object(probe, 'DoclingApiClient') as docling, patch.object(probe, '_resolve_embedding_profile', return_value=profile), \
         patch.object(probe, 'resolve_preparation', side_effect=lambda p:p), \
         patch.object(probe, 'prepare_chunks', side_effect=lambda chunks, *args: chunks), \
         patch.object(probe, '_embed_local_batch', return_value=[[1] if bad_stage == 'embedding' else [1, 2]]):
        docling.return_value.iter_chunks.return_value = ['wrong text' if bad_stage == 'parser' else expected]
        if bad_stage:
            with pytest.raises(ValueError, match='Docling' if bad_stage == 'parser' else 'Embedding'):
                probe.verify_pipeline()
        else:
            assert probe.verify_pipeline() == {'route':'local_fastembed', 'model':'local', 'dimensions':2}
        stages = [call.args[1] for call in progress.call_args_list]
        if bad_stage == 'parser':
            assert stages == ['parsing']
        elif bad_stage == 'embedding':
            assert stages == ['parsing', 'embedding']
        else:
            assert stages == ['parsing', 'embedding', 'checked']



def test_location_and_folder_require_native_verification():
    """GIVEN a reachable source WHEN its folder identity changes THEN the schedule remains inaccessible."""
    source_id, folder_id = str(uuid4()), str(uuid4())
    api = Mock()
    api.storage_sources.return_value = [SimpleNamespace(source_id=source_id, is_native=True, can_browse=True,
                                                        revision=3, display_name='Files')]
    choices = {}
    api.storage_action.return_value = {'probe_succeeded':False}
    with pytest.raises(ValueError, match='verify'):
        wizard._storage('location', choices, {'source':source_id}, api)
    api.storage_action.return_value = {'probe_succeeded':True}
    assert wizard._storage('location', choices, {'source':source_id}, api) == 'folder'
    with patch.object(wizard.WatchedFolderService, 'from_environment') as service:
        service.return_value.get_folder.return_value = SimpleNamespace(source_id=source_id, folder_id=folder_id,
            is_active=True, folder_path='Reports', filesystem_device_id='disk', filesystem_directory_id='original')
        api.inspect_mount.return_value = SimpleNamespace(device_id='disk', directory_id='replacement')
        with pytest.raises(ValueError, match='identity changed'):
            wizard._storage('folder', choices, {'folder':folder_id}, api)
        api.inspect_mount.return_value.directory_id = 'original'
        assert wizard._storage('folder', choices, {'folder':folder_id}, api) == 'schedule'
        assert choices['folder'] == folder_id


@pytest.mark.parametrize('scheduled', [False, True])
def test_full_index_retries_use_reserved_job(scheduled):
    """GIVEN a saved schedule choice WHEN start or an old retry action is replayed THEN the original job ID survives."""
    api = Mock()
    choices = {'folder':str(uuid4())}
    api.sync_schedule.return_value = {'enabled':True}
    assert wizard._storage('schedule', choices, {} if scheduled else {'action':'skip'}, api) == 'index'
    reservation = choices['job']
    assert choices['scheduled'] == scheduled
    for _ in range(2):
        assert wizard._storage('index', choices, {}, api) == 'progress'
        assert choices['job'] == reservation
    api.get_job.return_value.status = 'failed'
    assert wizard._storage('progress', choices, {}, api) == 'progress'
    assert choices['job'] == reservation


def test_role_separation_and_direct_urls():
    """GIVEN separate administrators WHEN they enter onboarding THEN each may change only steps owned by their role."""
    for role in (PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE):
        principal = Principal('subject','user',None,frozenset({role}))
        assert console_access_allowed(principal, 'POST', wizard.URL)
        assert wizard.allowed(principal,'review') == (role == PIPELINE_ADMIN_ROLE)
        assert wizard.allowed(principal,'location') == (role == INDEXING_ADMIN_ROLE)
    assert state.gated_path('/admin/folders/new') and state.gated_path('/admin/storage-sources')
    assert state.gated_path('/admin/indexing/reindex/full') and not state.gated_path('/admin/native-agent')


@pytest.fixture(scope='module')
def onboarding_database():
    """Install minimal dependent tables into the runner's empty test database and return its URL."""
    url = os.environ.get('PIPELINE_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Requires a disposable first-index PostgreSQL database.')
    with psycopg.connect(url) as conn:
        assert conn.info.dbname.startswith('rokorag_pipeline_test_')
        conn.execute('CREATE SCHEMA indexing; CREATE SCHEMA crawl; CREATE SCHEMA ai; CREATE SCHEMA admin; '
                     'CREATE TABLE crawl.folders(id uuid); CREATE TABLE ai.embedding_profiles(is_active bool,is_default bool,bifrost_model_id text); '
                     'CREATE TABLE admin.settings(setting_key text PRIMARY KEY, setting_value text, updated_at timestamptz); CREATE TABLE ai.model_deployments(id uuid,revision int); '
                     'CREATE TABLE indexing.sync_schedules(folder_id uuid, updated_at timestamptz); '
                     'CREATE TABLE indexing.bulk_index_jobs(id uuid, folder_id uuid, mode text, status text, indexed_count int, '
                     'provider_paused bool DEFAULT false, retry_after_at timestamptz)')
        migration = Path('deployment/sql/migrations/indexing/040_first_index_setup.sql').read_text().split('-- migrate:down')[0]
        conn.execute(migration)
        conn.execute(Path("deployment/sql/migrations/indexing/042_first_index_probe_progress.sql").read_text().split("-- migrate:down")[0])
    return url


@pytest.fixture
def fresh_install(onboarding_database, monkeypatch):
    """Reset this module's wizard and job data so each case starts as a new installation."""
    monkeypatch.setenv('DATABASE_URL', onboarding_database)
    with psycopg.connect(onboarding_database) as conn:
        conn.execute("DELETE FROM indexing.bulk_index_jobs; DELETE FROM indexing.sync_schedules; DELETE FROM admin.settings; "
                     "UPDATE indexing.first_index_setup SET step='embedding',revision=0,choices='{}'")
    return onboarding_database


@pytest.mark.postgres
def test_progress_visible_during_locked_submission(fresh_install):
    """GIVEN a locked wizard submission WHEN the probe changes stage THEN only its attempt sees the current stage."""
    attempt, other = uuid4(), uuid4()
    with state.edit_state(0), patch.object(probe, 'settings', SimpleNamespace(database_url=fresh_install)):
        for stage in ('parsing', 'embedding', 'checked'):
            probe._publish_stage(attempt, stage)
            assert state.probe_stage(attempt) == stage
            assert state.probe_stage(other) is None


@pytest.mark.postgres
def test_transcription_preference_survives_console_sessions(fresh_install, monkeypatch):
    """GIVEN CPU audio support WHEN the preference changes THEN workers and folder forms share the durable choice."""
    from app.services.docling_parsing_settings import DoclingParsingSettings
    from console.services.file_type_service import supported_include_patterns
    from shared.docling_audio import audio_enabled

    monkeypatch.setenv('ROKORAG_AUDIO_ENABLED', 'true')
    monkeypatch.setenv('ROKORAG_AUDIO_DEFAULT', 'false')
    monkeypatch.delenv('ROKORAG_PARSING_GPU_UUID', raising=False)
    service = DoclingParsingSettings(fresh_install)
    assert not audio_enabled() and '*.wav' not in supported_include_patterns()
    service.save(True, None, 300, True)
    assert audio_enabled() and '*.wav' in supported_include_patterns()
    service.save(True, None, 300)
    assert DoclingParsingSettings(fresh_install).get()['audio_enabled']
    service.save(True, None, 300, False)
    monkeypatch.delenv('ROKORAG_AUDIO_DEFAULT')
    assert not audio_enabled()
    with psycopg.connect(fresh_install) as conn:
        conn.execute("DELETE FROM admin.settings WHERE setting_key='docling_transcribe_audio'")
    assert audio_enabled()  # Existing Linux installation with transcription enabled before upgrade.


@pytest.mark.postgres
def test_persisted_resume_and_successful_empty_full_index(fresh_install):
    """GIVEN a disposable installation WHEN another session resumes THEN only its successful full job retires the wizard."""
    url = fresh_install
    step, rev, choices = state.read_state()
    assert step == 'embedding'
    folder, job = uuid4(), uuid4()
    with state.edit_state(rev) as (conn, _, choices):
        choices.update(folder=str(folder), job=str(job), verified=state.pipeline_signature(conn))
        state.advance(conn, 'index', choices)
    with pytest.raises(ValueError, match='advanced'), state.edit_state(rev):
        pass
    with psycopg.connect(url) as conn:
        conn.execute("INSERT INTO indexing.bulk_index_jobs VALUES (%s,%s,'update','completed',1)", (uuid4(), folder))
    assert state.read_state()[0] == 'index'
    with psycopg.connect(url) as conn:
        conn.execute("INSERT INTO indexing.bulk_index_jobs VALUES (%s,%s,'force','running',0)", (job, folder))
    assert state.read_state()[0] == 'progress'
    with psycopg.connect(url) as conn:
        conn.execute("UPDATE indexing.bulk_index_jobs SET status='completed' WHERE id=%s", (job,))
    assert state.read_state()[0] == 'complete'
    assert state.read_state()[2]['indexed'] == 0
    with psycopg.connect(url) as conn:
        conn.execute('DELETE FROM indexing.bulk_index_jobs')
        conn.execute('INSERT INTO crawl.folders VALUES (%s)', (folder,))
        conn.execute('DROP TABLE indexing.first_index_setup')
        conn.execute(Path('deployment/sql/migrations/indexing/040_first_index_setup.sql').read_text().split('-- migrate:down')[0])
    assert state.read_state()[0] == 'complete'


@pytest.mark.postgres
@pytest.mark.parametrize(('cloud', 'skip_index'), [(False, False), (True, False), (True, True)])
def test_console_resumes_first_index_through_authenticated_routes(fresh_install, cloud, skip_index):
    """GIVEN verified setup WHEN the administrator skips or starts indexing THEN the dashboard opens with zero or one job."""
    from console import main
    principal = Principal('tester', 'Tester', None, frozenset({PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE}),
                          'test-issuer', str(uuid4()))
    source, folder, provider = (str(uuid4()) for _ in range(3))
    local_model = SimpleNamespace(model_name=wizard.DEFAULT_MODEL, downloaded=False, dimensions=384, size_gb=0.1)
    folder_row = SimpleNamespace(source_id=source, folder_id=folder, folder_path='Docs', is_active=True,
                                 filesystem_device_id='dev', filesystem_directory_id='dir')
    route = 'cloud_bifrost' if cloud else 'local_fastembed'
    model_id = str(uuid4()) if cloud else wizard.DEFAULT_MODEL
    api = Mock()
    api.docling_parsing_options.return_value = dict(ocr_enabled=True, choices={}, gpu_available=False, timeout_seconds=300, audio_available=True, audio_enabled=False)
    api.verify_pipeline.return_value = dict(route=route, model=model_id, dimensions=384)
    api.storage_sources.return_value = [SimpleNamespace(source_id=source, display_name='Files', is_native=True,
                                                        can_browse=True, revision=1)]
    api.storage_action.return_value = {'probe_succeeded': True}
    api.inspect_mount.return_value = SimpleNamespace(device_id='dev', directory_id='dir')
    api.sync_schedule.return_value = {'enabled':True}

    def start_job(selected_folder, reserved_id):
        """Emulate successful queue admission at the remote service's transaction boundary."""
        with psycopg.connect(fresh_install) as conn:
            conn.execute("INSERT INTO indexing.bulk_index_jobs VALUES (%s,%s,'force','running',0)", (reserved_id, selected_folder))

    def visit(step, **fields):
        """Start a new browser session and submit the revision displayed by the persisted wizard step."""
        client = TestClient(main.app, follow_redirects=False)
        assert 'Continue setup' in client.get('/').text
        response = client.get(wizard.URL)
        assert response.status_code == 200 and wizard.TITLES[step] in response.text
        assert re.search(r'<a href="/"[^>]*>Exit the wizard</a>', response.text)
        assert state.read_state()[0] == step
        response = client.post(wizard.URL, data={'revision':state.read_state()[1], **fields},
                               headers={'HX-Request':'true', 'X-CSRF-Token':'test'})
        assert response.headers.get('HX-Redirect') == ('/' if step == 'index' else wizard.URL), response.text

    api.start_first_index.side_effect = start_job
    with patch.object(main, 'oidc_auth_service') as auth, patch.object(main, 'identity_bootstrap_service') as identity, \
         patch.object(main, 'setup_checklist_service'), patch.object(main, 'NavigationService'), \
         patch.object(wizard.IndexingService, 'from_environment', return_value=api), \
         patch.object(wizard.FastEmbedModelService, 'from_environment') as local, \
         patch.object(wizard, 'ModelSourceStore') as store, patch.object(wizard, '_models') as models, \
         patch.object(wizard.WatchedFolderService, 'from_environment') as folders, patch.object(wizard, 'EmbeddingProfileService'), \
         patch.object(wizard, 'audit_call', side_effect=lambda ctx, op, name, fn: fn()):
        identity.return_value.get_state.return_value.setup_required = False
        auth.return_value.authenticate.return_value = principal
        auth.return_value.csrf_is_valid.return_value = True
        local.return_value.download_status.return_value = {'state': 'waiting'}
        local.return_value.get_model.return_value = local_model
        local.return_value.list_models.return_value = [local_model]
        store.return_value.list_sources.return_value = [SimpleNamespace(id=provider, label='Example')]
        store.return_value.source.return_value = SimpleNamespace(id=provider, local_name='Example', provider='openai')
        models.return_value = [SimpleNamespace(model_id=model_id, model_name='Example', output_vector_size=384)]
        folders.return_value.list_folders.return_value = [folder_row]
        folders.return_value.get_folder.return_value = folder_row
        client = TestClient(main.app, follow_redirects=False)
        assert client.get('/admin/folders').headers['location'] == wizard.URL
        assert client.post('/admin/folders', headers={'HX-Request':'true','X-CSRF-Token':'test'}).headers['HX-Redirect'] == wizard.URL
        visit('embedding', route=route)
        if cloud:
            visit('provider', provider=provider)
        visit('model', model=model_id)
        if not cloud:
            local.return_value.start_download.side_effect = RuntimeError('Model download interrupted')
            failed = client.post(wizard.URL, data={'revision':state.read_state()[1], 'action':'download'}, headers={'X-CSRF-Token':'test'})
            assert 'Model download interrupted' in failed.text
            assert state.read_state()[0] == 'download' and state.read_state()[2]['model'] == model_id
            local.return_value.start_download.side_effect = None
            local.return_value.start_download.return_value = SimpleNamespace(downloaded=True)
            visit('download', action='download')
            local_model.downloaded = True
            local.return_value.download_status.return_value = {'state': 'complete'}
            visit('download', action='continue')
        visit('docling', ocr='on')
        if cloud:
            api.verify_pipeline.side_effect = RuntimeError('Embedding provider rejected the request')
            failed = client.post(wizard.URL, data={'revision':state.read_state()[1]}, headers={'X-CSRF-Token':'test'})
            assert 'Embedding provider rejected' in failed.text and state.read_state()[0] == 'review'
            assert client.get('/admin/folders/new').headers['location'] == wizard.URL
            api.verify_pipeline.side_effect = None
        visit('review')
        if not cloud:
            with psycopg.connect(fresh_install) as conn:
                conn.execute("INSERT INTO admin.settings VALUES ('docling_do_ocr','false')")
            assert client.get('/admin/folders/new').headers['location'] == wizard.URL
            visit('review')
        if cloud:
            visit('location', source=source)
            visit('folder', folder=folder)
        else:
            # New sessions must recover the IDs even if a probe fails after
            # creation. Replaying the original POST must not create a duplicate.
            new_source = api.storage_sources.return_value[0]
            api.storage_sources.return_value = []
            api.storage_capabilities.return_value = {'native': True, 'connected': True}
            def create_location(values):
                """Expose the newly created, disabled source to later Native queries."""
                new_source.can_browse = False
                api.storage_sources.return_value = [new_source]
                return new_source
            def activate_or_probe(identifier, action, revision):
                """Enable the source on activation and simulate an inaccessible path on its first probe."""
                if action == 'activate':
                    new_source.can_browse = True
                return {'probe_succeeded': False, 'probe_message': 'Access denied for this path'}
            api.create_storage_source.side_effect = create_location
            api.storage_action.side_effect = activate_or_probe
            posted = {'revision':state.read_state()[1], 'display_name':'Files', 'source_type':'local_ntfs',
                      'source_location':'D:\\', 'mode':'new'}
            failed = client.post(wizard.URL, data=posted, headers={'X-CSRF-Token':'test'})
            assert 'Access denied for this path' in failed.text and 'Retry verification' in failed.text
            assert state.read_state()[2]['source'] == source
            client.post(wizard.URL, data=posted, headers={'X-CSRF-Token':'test'})
            api.storage_action.side_effect = None
            visit('location', action='verify_saved')
            assert api.create_storage_source.call_count == 1
            folders.return_value.list_folders.return_value = []
            folders.return_value.create_folder.return_value = folder_row
            api.inspect_mount.side_effect = RuntimeError('Folder is temporarily unavailable')
            failed = client.post(wizard.URL, data={'revision':state.read_state()[1], 'folder_path':'Reports',
                                 'include_patterns':'*.pdf'}, headers={'X-CSRF-Token':'test'})
            assert 'Folder is temporarily unavailable' in failed.text and state.read_state()[2]['folder'] == folder
            api.inspect_mount.side_effect = None
            visit('folder', action='verify_saved')
            assert folders.return_value.create_folder.call_count == 1
            visit('schedule', action='back')
            assert 'Saved folder' in client.get(wizard.URL).text
            visit('folder', action='verify_saved')
        if cloud:
            assert state.read_state()[0] == 'schedule'
            # The browser closed immediately after the schedule editor committed.
            with psycopg.connect(fresh_install) as conn:
                conn.execute('INSERT INTO indexing.sync_schedules VALUES (%s, now())', (folder,))
        else:
            visit('schedule', action='skip')
        revision = state.read_state()[1]
        if skip_index:
            visit('index', action='skip')
            step, _, choices = state.read_state()
            assert step == 'complete' and choices['scheduled'] and choices['folder'] == folder
            assert client.get(wizard.URL).headers['location'] == '/'
            assert 'First full index completed' not in client.get('/?first_index=finished').text
            with psycopg.connect(fresh_install) as conn:
                assert conn.execute('SELECT count(*) FROM indexing.bulk_index_jobs').fetchone() == (0,)
                assert conn.execute('SELECT folder_id FROM indexing.sync_schedules').fetchone() == (UUID(folder),)
            return
        api.start_first_index.side_effect = RuntimeError('Index queue unavailable')
        failed = client.post(wizard.URL, data={'revision':revision}, headers={'X-CSRF-Token':'test'})
        assert 'Index queue unavailable' in failed.text and 'Start index and continue' in failed.text
        api.start_first_index.side_effect = start_job
        visit('index')
        client.post(wizard.URL, data={'revision':revision}, headers={'X-CSRF-Token':'test'})
        assert state.read_state()[0] == 'progress'
        assert client.get(wizard.URL).headers['location'] == '/'
        assert 'View indexing' in client.get('/').text
        assert 'Indexing will continue in the background while you finish setup.' in client.get('/').text
        assert client.get('/admin/folders/new').status_code == 200
        with psycopg.connect(fresh_install) as conn:
            assert conn.execute('SELECT count(*) FROM indexing.bulk_index_jobs').fetchone() == (1,)
            conn.execute('UPDATE indexing.bulk_index_jobs SET indexed_count=1051')
        assert '1051 indexed' in client.get('/').text
        with psycopg.connect(fresh_install) as conn:
            conn.execute("UPDATE indexing.bulk_index_jobs SET status='completed'")
        assert client.get(wizard.URL).headers['location'] == '/?first_index=finished'
