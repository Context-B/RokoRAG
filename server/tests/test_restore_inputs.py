from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.deployment import backup_package, restore_inputs as inputs
from scripts import restore_backup
from scripts.setup.lifecycle_launchers import write_launchers


def test_key_file_comments_and_paste(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with path.
    WHEN inputs.read_identity() runs.
    THEN inputs.read_identity() equals key.
    """
    _, key = backup_package.generate_key()
    path = tmp_path / 'key with spaces.txt'
    path.write_text('# created for backups\n# public key: age1example\n' + key + '\n')
    assert inputs.read_identity(path) == key
    answers = iter(['1', str(path)])
    monkeypatch.setattr('builtins.input', lambda message: next(answers))
    assert inputs.read_identity() == key
    monkeypatch.setattr('builtins.input', lambda message: '2')
    monkeypatch.setattr(inputs.getpass, 'getpass', lambda message: key)
    assert inputs.read_identity() == key


@pytest.mark.parametrize('content', ['', 'age1public', 'bad-private-secret', '# comment\n', 'one\ntwo'])
def test_invalid_key_never_echoed(tmp_path, content):
    """
    GIVEN restore inputs with the supplied content cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and 'bad-private-secret' is absent from str().
    """
    path = tmp_path / 'key'; path.write_text(content)
    with pytest.raises(ValueError) as error:
        inputs.read_identity(path)
    assert 'bad-private-secret' not in str(error.value)


def test_multiple_valid_keys_rejected(tmp_path):
    """
    GIVEN the restore inputs case configured with key and path.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    key = backup_package.generate_key()[1]
    path = tmp_path / 'key'; path.write_text(key + '\n' + key)
    with pytest.raises(ValueError, match='exactly one'):
        inputs.read_identity(path)


def test_missing_backup_rejected_before_config_or_secret(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with secret.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and secret receives no calls.
    """
    secret = Mock(); monkeypatch.setattr(inputs, 'read_identity', secret)
    config = Mock(); monkeypatch.setattr(restore_backup.ops, 'load_configuration', config)
    with pytest.raises(ValueError, match='Backup file'):
        restore_backup.restore(tmp_path / 'settings', tmp_path / 'missing', tmp_path)
    secret.assert_not_called(); config.assert_not_called()


def test_choose_backup_and_cancel(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with path and answers.
    WHEN inputs.choose_backup() runs.
    THEN inputs.choose_backup() equals path and inputs.Cancelled is raised.
    """
    path = tmp_path / 'backup-fixture.tar.age'; path.write_bytes(b'backup')
    answers = iter(['', '99', '1'])
    monkeypatch.setattr('builtins.input', lambda message: next(answers))
    assert inputs.choose_backup(tmp_path) == path
    monkeypatch.setattr('builtins.input', lambda message: 'q')
    with pytest.raises(inputs.Cancelled):
        inputs.choose_backup(tmp_path)


def test_empty_list_custom_path(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with path and answers.
    WHEN inputs.choose_backup() runs.
    THEN inputs.choose_backup() equals path.
    """
    path = tmp_path / 'custom name.age'; path.write_bytes(b'backup')
    answers = iter(['p', str(path)])
    monkeypatch.setattr('builtins.input', lambda message: next(answers))
    assert inputs.choose_backup(tmp_path) == path


def test_help_without_configuration_or_root(monkeypatch, capsys):
    """
    GIVEN the restore inputs fixtures used by this case.
    WHEN restore_backup.main() runs.
    THEN restore_backup.main() equals 0 and flag appears in text.
    """
    config = Mock(side_effect=AssertionError('must not load configuration'))
    monkeypatch.setattr(restore_backup.ops, 'load_configuration', config)
    assert restore_backup.main(['--help']) == 0
    text = capsys.readouterr().out
    for flag in ('--package', '--staging', '--config', '--identity-file', '--yes'):
        assert flag in text


def test_noninteractive_missing_flags_never_prompts(monkeypatch):
    """
    GIVEN the restore inputs fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN noninteractive missing flags never prompts.
    """
    monkeypatch.setattr(restore_backup.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr('builtins.input', Mock(side_effect=AssertionError('must not prompt')))
    with pytest.raises(SystemExit) as error:
        restore_backup.main(['restore', '--package', '/backup', '--staging', '/work', '--yes'])
    assert error.value.code == 2


def test_restore_launcher_bundle_and_runtime(tmp_path):
    """
    GIVEN the restore inputs fixtures used by this case.
    WHEN write_launchers() runs.
    THEN 'scripts/restore.sh' appears in text and (tmp_path / 'restore.ps1').exists() is
      false or empty.
    """
    write_launchers(tmp_path)
    text = (tmp_path / 'restore.sh').read_text()
    assert 'scripts/restore.sh' in text
    assert not (tmp_path / 'restore.ps1').exists()
    write_launchers(tmp_path, runtime='/opt/rokorag/runtime-example')
    assert '/opt/rokorag/runtime-example' in (tmp_path / 'restore.sh').read_text()


def test_unattended_flags_reach_engine_without_prompting(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with package and key.
    WHEN restore_backup.main() runs.
    THEN restore_backup.main() equals 0 and engine.call_args.kwargs equals
      {'identity_file': key, 'yes': True}.
    """
    from contextlib import nullcontext
    import shared.native_enrollment
    from types import SimpleNamespace
    package = tmp_path / 'backup.age'; package.write_bytes(b'fixture')
    key = tmp_path / 'identity.txt'
    monkeypatch.setattr(restore_backup, 'os', SimpleNamespace(name='posix', geteuid=lambda: 0, umask=lambda mode: None))
    monkeypatch.setattr(restore_backup.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(restore_backup.ops, 'load_configuration', lambda path: {'stack': 'fixture'})
    monkeypatch.setattr(restore_backup, 'installation_directory', lambda stack: tmp_path)
    monkeypatch.setattr(shared.native_enrollment, 'installation_lock', lambda path: nullcontext())
    monkeypatch.setattr('builtins.input', Mock(side_effect=AssertionError('must not prompt')))
    engine = Mock(); monkeypatch.setattr(restore_backup, 'restore', engine)
    assert restore_backup.main(['restore', '--package', str(package), '--staging', str(tmp_path),
                                '--identity-file', str(key), '--yes']) == 0
    assert engine.call_args.kwargs == {'identity_file': key, 'yes': True}


def test_filename_and_key_file_retries(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with package and answers.
    WHEN inputs.backup_path() runs.
    THEN filename and key file retries.
    """
    package = tmp_path / 'backup.age'; package.write_bytes(b'fixture')
    answers = iter(['missing-again', str(package)])
    monkeypatch.setattr('builtins.input', lambda message: next(answers))
    assert inputs.backup_path(tmp_path / 'missing') == package
    key = backup_package.generate_key()[1]
    path = tmp_path / 'key'; path.write_text(key)
    answers = iter([str(tmp_path / 'missing-again'), str(path)])
    monkeypatch.setattr('builtins.input', lambda message: next(answers))
    assert inputs.retry_identity(tmp_path / 'missing', interactive=True) == key


def test_paste_retries_and_hidden_cancel(monkeypatch):
    """
    GIVEN the restore inputs case configured with key and secrets.
    WHEN inputs.retry_identity() runs.
    THEN paste retries and hidden cancel.
    """
    key = backup_package.generate_key()[1]
    secrets = iter(['bad', key])
    monkeypatch.setattr('builtins.input', lambda message: '2')
    monkeypatch.setattr(inputs.getpass, 'getpass', lambda message: next(secrets))
    assert inputs.retry_identity(interactive=True) == key
    monkeypatch.setattr(inputs.getpass, 'getpass', lambda message: 'cancel')
    with pytest.raises(inputs.Cancelled):
        inputs.retry_identity(interactive=True)


def test_wrong_key_retry_cleans_temporary_files(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with source and package.
    WHEN tmp_path.glob() runs.
    THEN list() is false or empty and (files / 'database.tar').read_bytes() equals
      b'database'.
    """
    public, key = backup_package.generate_key()
    source = tmp_path / 'source'; source.write_bytes(b'database')
    package = tmp_path / 'backup.age'
    backup_package.create(package, {'database.tar': source}, {}, public)
    keys = iter([backup_package.generate_key()[1], key])
    monkeypatch.setattr(inputs, 'retry_identity', lambda *a, **kw: next(keys))
    def prompt(message):
        assert not list(tmp_path.glob('recovery-*'))
        return '1'
    monkeypatch.setattr(inputs, 'prompt', prompt)
    with inputs.verified_input(package, None, tmp_path, 100000, tmp_path, interactive=True) as (_, files, _):
        assert (files / 'database.tar').read_bytes() == b'database'
    assert not list(tmp_path.glob('recovery-*'))


def test_capacity_failure_does_not_retry_key(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with source and package.
    WHEN pytest.raises() runs.
    THEN capacity failure does not retry key.
    """
    public, key = backup_package.generate_key()
    source = tmp_path / 'source'; source.write_bytes(b'database')
    package = tmp_path / 'backup.age'
    backup_package.create(package, {'database.tar': source}, {}, public)
    monkeypatch.setattr(inputs, 'retry_identity', lambda *a, **kw: key)
    monkeypatch.setattr(inputs, 'prompt', Mock(side_effect=AssertionError('must not retry capacity')))
    with pytest.raises(ValueError, match='budget'):
        with inputs.verified_input(package, None, tmp_path, 1, tmp_path, interactive=True):
            pytest.fail('Exceeded budget')
    assert not list(tmp_path.glob('recovery-*'))


def test_unattended_wrong_key_fails_once(tmp_path, monkeypatch):
    """
    GIVEN the restore inputs case configured with source and package.
    WHEN pytest.raises() runs.
    THEN unattended wrong key fails once.
    """
    public, _ = backup_package.generate_key()
    source = tmp_path / 'source'; source.write_bytes(b'data')
    package = tmp_path / 'backup.age'
    backup_package.create(package, {'database.tar': source}, {}, public)
    keyfile = tmp_path / 'key'; keyfile.write_text(backup_package.generate_key()[1])
    monkeypatch.setattr(inputs, 'prompt', Mock(side_effect=AssertionError('must not prompt')))
    with pytest.raises(backup_package.DecryptionError):
        with inputs.verified_input(package, keyfile, tmp_path, 100000, tmp_path, interactive=False):
            pytest.fail('Wrong key accepted')
