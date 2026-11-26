"""Documentation bundle: what users and chat assistants receive, and broken-link checks."""
import importlib.util
from pathlib import Path
import shutil
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


docs_bundle = load('rokorag_docs_bundle', ROOT / 'build/scripts/docs_bundle.py')
builder = load('rokorag_build_release_docs', ROOT / 'build/scripts/build_release.py')

FIXTURE = {
    'START-HERE.md': '''# Start here

See [tasks](how-can-i.md).
''',
    'how-can-i.md': '''# How can I

[Guide](configure/guide.md)
''',
    'reference/terms.md': '''# Terms
''',
    'configure/guide.md': '''# Guide

Steps.
''',
    'records/old-plan.md': '''# Superseded plan
''',
}


def write_docs(docs):
    """Create a minimal docs tree: the three entry files, one linked guide, one unlinked record."""
    for name, text in FIXTURE.items():
        path = docs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    return docs


def test_bundle_follows_goal_index_and_excludes_records(tmp_path):
    """
    GIVEN a docs tree where the goal index links one guide and a record is linked from nowhere.
    WHEN the default bundle is assembled.
    THEN it starts with the assistant instructions, includes the linked guide,
    and leaves the record out, so assistants never read superseded material.
    """
    write_docs(tmp_path / 'docs')
    files = docs_bundle.documentation_files(tmp_path)
    text = docs_bundle.bundle(files, tmp_path, source='commit test')
    assert files[:3] == ['docs/START-HERE.md', 'docs/how-can-i.md', 'docs/reference/terms.md']
    assert 'docs/configure/guide.md' in files
    assert 'docs/records/old-plan.md' not in files
    assert text.startswith('RokoRAG documentation bundle')
    assert 'from commit test.' in text
    assert text.index('===== FILE: docs/START-HERE.md') < text.index('===== FILE: docs/configure/guide.md')


def test_link_check_rejects_wrong_letter_case(tmp_path):
    """
    GIVEN a guide whose link differs from the target file name only in letter case.
    WHEN the link target is checked.
    THEN it is reported missing even on a case-insensitive file system,
    because GitHub and Linux would not resolve it.
    """
    docs = write_docs(tmp_path / 'docs')
    assert docs_bundle.exists_exact(docs / 'configure/guide.md', tmp_path)
    assert not docs_bundle.exists_exact(docs / 'configure/Guide.md', tmp_path)


def test_release_payload_contains_documentation_bundle(tmp_path):
    """
    GIVEN a release build whose docs/ snapshot holds the entry files and a linked guide.
    WHEN the documentation stage runs for a committed revision.
    THEN the Linux payload contains docs/rokorag-docs.md, headed with that
    revision, so installed systems carry the help that matches their release.
    """
    fixture = write_docs(tmp_path / 'fixture')

    def fake_checkout(repository, commit, destination):
        shutil.copytree(fixture, destination)

    payload = tmp_path / 'payload'
    with patch.object(builder, 'checkout', fake_checkout):
        written = builder.stage_documentation(tmp_path / 'work', payload, 'abcdef0123456789')
    assert written == payload / 'docs/rokorag-docs.md'
    text = written.read_text(encoding='utf-8')
    assert 'from commit abcdef012345.' in text
    assert 'uncommitted' not in text
    assert '===== FILE: docs/configure/guide.md' in text
