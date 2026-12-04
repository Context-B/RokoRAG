"""Exercise watched-folder Console forms, scope rules, and template rendering.

Pytest and unittest discover the test cases. They read local templates and
parser configuration and substitute fixtures for external services.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from jinja2 import Environment, FileSystemLoader, select_autoescape
from console.services.file_type_service import supported_include_patterns

from console.services.watched_folder_service import (
    AvailableSourceFolder,
    ExtensionCount,
    WatchedFolder,
    WatchedFolderError,
    WatchedFolderService,
    arrange_folder_hierarchy,
    normalize_folder_path,
    parse_patterns,
)
from console.services.indexing_service import (
    AvailableFolder,
    IndexingServiceError,
    StorageSourceResult,
)


def folder(identifier: str, path: str, indexed_files: int = 0) -> WatchedFolder:
    return WatchedFolder(
        folder_id=identifier,
        folder_path=path,
        is_active=True,
        include_patterns=("*",),
        exclude_patterns=(),
        indexed_files=indexed_files,
    )


class WatchedFolderHierarchyTests(unittest.TestCase):
    def test_retry_policy_form_values_and_validation(self):
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN watched_folder_input() runs.
        THEN values.sync_retry_policy equals 'cooldown' and int() equals 48.
        """
        from console.main import watched_folder_input
        values=watched_folder_input({'folder_path':'Reports','include_patterns':'*',
                                    'sync_retry_policy':'cooldown','sync_retry_hours':'48'})
        self.assertEqual(values.sync_retry_policy,'cooldown')
        self.assertEqual(int(values.sync_retry_hours),48)
        WatchedFolderService('unused')._validated(values)
        from dataclasses import replace
        for bad in (replace(values,sync_retry_policy='unknown'),replace(values,sync_retry_hours='bad'),
                    replace(values,sync_retry_hours=0)):
            with self.assertRaises(WatchedFolderError):
                WatchedFolderService('unused')._validated(bad)

    def test_source_root_owns_relative_descendants(self) -> None:
        """
        GIVEN the watched folder console case configured with arranged.
        WHEN folder() runs.
        THEN by_id['child'].parent_id equals 'root' and by_id['nested'].parent_id equals
          'child'.
        """
        arranged = arrange_folder_hierarchy([folder('root', '.'), folder('child', 'Finance'),
                                             folder('nested', 'Finance/Reports')])
        by_id = {item.folder_id: item for item in arranged}
        self.assertEqual(by_id['child'].parent_id, 'root')
        self.assertEqual(by_id['nested'].parent_id, 'child')

    def test_windows_folder_hierarchy_uses_nearest_configured_path_parent(self) -> None:
        """
        GIVEN the watched folder console case configured with arranged.
        WHEN folder() runs.
        THEN Windows folder hierarchy uses nearest configured path parent.
        """
        arranged = arrange_folder_hierarchy(
            [
                folder("legal", r"D:\Data\Legal"),
                folder("root", r"D:\Data"),
                folder("contracts", r"D:\Data\Legal\Contracts"),
                folder("archive", r"D:\Archive"),
            ]
        )

        by_id = {item.folder_id: item for item in arranged}
        self.assertIsNone(by_id["root"].parent_id)
        self.assertEqual(by_id["legal"].parent_id, "root")
        self.assertEqual(by_id["contracts"].parent_id, "legal")
        self.assertEqual(by_id["contracts"].depth, 2)
        self.assertIsNone(by_id["archive"].parent_id)

    def test_path_component_boundaries_do_not_create_false_parents(self) -> None:
        """
        GIVEN the watched folder console case configured with arranged.
        WHEN all() runs.
        THEN all() is true.
        """
        arranged = arrange_folder_hierarchy(
            [folder("data", "/srv/data"), folder("database", "/srv/database")]
        )

        self.assertTrue(all(item.parent_id is None for item in arranged))

    def test_identical_paths_in_different_sources_are_independent(self) -> None:
        """
        GIVEN the watched folder console case configured with first and second.
        WHEN all() runs.
        THEN identical paths in different sources are independent.
        """
        first = folder("first", "Finance")
        second = WatchedFolder(
            folder_id="second",
            source_id="source-2",
            folder_path="Finance/Reports",
            is_active=True,
            include_patterns=("*",),
            exclude_patterns=(),
            indexed_files=0,
        )

        arranged = arrange_folder_hierarchy([first, second])

        self.assertTrue(all(item.parent_id is None for item in arranged))

    def test_list_folders_can_be_scoped_to_one_storage_source(self) -> None:
        """
        GIVEN the watched folder console case configured with cursor and connection.
        WHEN list_folders() runs.
        THEN [item.folder_id for item in folders] equals ['folder-1'] and
          folders[0].source_name equals 'Finance share'.
        """
        cursor = MagicMock()
        cursor.fetchall.side_effect = [
            [
                (
                    "folder-1",
                    "source-1",
                    "Finance share",
                    "smb",
                    "Reports",
                    True,
                    "10",
                    "20", "every", 24,
                ),
                (
                    "folder-2",
                    "source-2",
                    "Legal share",
                    "nfs",
                    "Contracts",
                    True,
                    "30",
                    "40", "cooldown", 48,
                ),
            ],
            [],
            [],
        ]
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        connect = MagicMock()
        connect.return_value.__enter__.return_value = connection

        with patch(
            "console.services.watched_folder_service.psycopg.connect", connect
        ):
            folders = WatchedFolderService("postgresql://unused").list_folders(
                "source-1"
            )

        self.assertEqual([item.folder_id for item in folders], ["folder-1"])
        self.assertEqual(folders[0].source_name, "Finance share")

    def test_normalization_accepts_named_relative_descendants(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN normalize_folder_path() runs.
        THEN normalization accepts named relative descendants.
        """
        self.assertEqual(normalize_folder_path(r"Legal\Contracts"), "Legal/Contracts")
        self.assertEqual(normalize_folder_path("Finance/Reports"), "Finance/Reports")
        self.assertEqual(normalize_folder_path("/Finance"), "Finance")
        self.assertEqual(normalize_folder_path("/Finance/Reports"), "Finance/Reports")

    def test_normalization_accepts_full_host_path_beneath_source_root(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN normalize_folder_path() runs.
        THEN normalization accepts full host path beneath source root.
        """
        self.assertEqual(
            normalize_folder_path(
                r"D:\python\testdata\Finance\Reports",
                r"D:\python\testdata",
            ),
            "Finance/Reports",
        )

    def test_normalization_rejects_full_host_path_outside_source_root(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN normalize_folder_path() runs.
        THEN normalization rejects full host path outside source root.
        """
        with self.assertRaisesRegex(WatchedFolderError, "outside"):
            normalize_folder_path(r"D:\other\Finance", r"D:\python\testdata")

    def test_normalization_accepts_explicit_source_root(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN normalize_folder_path() runs.
        THEN normalization accepts explicit source root.
        """
        self.assertEqual(normalize_folder_path('.'), '.')
        self.assertEqual(normalize_folder_path(r'D:\Documents', r'D:\Documents'), '.')

    def test_normalization_rejects_unc_drive_and_parent_paths(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN normalize_folder_path() runs.
        THEN normalization rejects unc drive and parent paths.
        """
        for value in ("", "/", "../Legal", "//server/share", r"D:\Documents"):
            with self.subTest(value=value), self.assertRaises(WatchedFolderError):
                normalize_folder_path(value)

    def test_pattern_parser_deduplicates_without_combining_include_and_exclude(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN parse_patterns() runs.
        THEN parse_patterns() equals ('*.pdf', '*.docx') and parse_patterns() equals
          ('**/temp/**', '*.bak').
        """
        self.assertEqual(
            parse_patterns("*.pdf\n*.docx\n*.pdf\n", "include_patterns"),
            ("*.pdf", "*.docx"),
        )
        self.assertEqual(
            parse_patterns("**/temp/**\n*.bak", "exclude_patterns"),
            ("**/temp/**", "*.bak"),
        )


class WatchedFolderTemplateTests(unittest.TestCase):
    def setUp(self) -> None:
        template_root = Path(__file__).parents[1] / "console" / "templates"
        self.environment = Environment(
            loader=FileSystemLoader(template_root),
            autoescape=select_autoescape(("html",)),
        )
        self.environment.globals["supported_include_patterns"] = supported_include_patterns

    def test_supported_patterns_follow_configured_routes(self):
        """
        GIVEN legacy routes, overrides, and an audio file with a fallback parser
        WHEN transcription is disabled
        THEN the picker retains routable extensions and skips explicitly disabled ones.
        """
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "file-types.toml"
            config.write_text('''[file_types.extension_map]
".legacy" = "text"
".disabled" = "text"
[file_types.extension_routes]
".pdf" = ["docling"]
".txt" = "text"
".mp3" = ["docling", "text"]
".disabled" = []
".dclg.xml" = ["structured_text"]
''')
            with patch.dict('os.environ', ROKORAG_AUDIO_ENABLED='false'):
                self.assertEqual(supported_include_patterns(config),
                                 ['*.dclg.xml', '*.legacy', '*.mp3', '*.pdf', '*.txt'])

    def test_button_only_offers_transcription_when_enabled(self):
        """GIVEN the packaged parser routes and setup's audio processing choice
        WHEN the watched-folder dialog renders the supported file types button
        THEN it offers all six audio extensions only on transcription-enabled installs.
        """
        template = self.environment.get_template('admin/partials/supported_file_patterns.html')
        for enabled in ('false', 'true'):
            with self.subTest(enabled=enabled), patch('console.services.file_type_service.audio_enabled', return_value=enabled == 'true'):
                html = template.render()
                for pattern in ('*.wav', '*.mp3', '*.m4a', '*.aac', '*.ogg', '*.flac'):
                    self.assertEqual(pattern in html, enabled == 'true', pattern)
                self.assertIn('*.pdf', html)

    def test_new_folder_starts_with_the_supported_patterns(self):
        """GIVEN either audio setting WHEN Add watched folder opens THEN it pre-fills the supported globs one per line."""
        from fastapi import Request
        from console.main import new_watched_folder

        request = Request({'type': 'http', 'headers': []})
        guidance = {'selected_source': SimpleNamespace(source_id='drive', display_name='Drive D')}
        for enabled in ('false', 'true'):
            with self.subTest(enabled=enabled), patch('console.services.file_type_service.audio_enabled', return_value=enabled == 'true'), \
                    patch('console.main.watched_folder_guidance', return_value=guidance):
                html = new_watched_folder(request, 'drive').body.decode()
                patterns = '\n'.join(supported_include_patterns())
                self.assertIn(f'required>{patterns}</textarea>', html)
                self.assertIn(f'data-patterns="{patterns}"', html)

    def test_supported_types_button_contains_patterns_without_submitting(self):
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN render() runs.
        THEN 'Add supported file types' appears in html and 'type="button"' appears in
          html.
        """
        html = self.environment.get_template('admin/partials/supported_file_patterns.html').render()
        self.assertIn('Add supported file types', html)
        self.assertIn('type="button"', html)
        self.assertIn('*.pdf', html)
        self.assertIn('*.txt', html)

    def test_folder_list_shows_hierarchy_rules_totals_and_scoped_actions(self) -> None:
        """
        GIVEN the watched folder console case configured with folders.
        WHEN render() runs.
        THEN folder list shows hierarchy rules totals and scoped actions.
        """
        folders = arrange_folder_hierarchy(
            [
                folder("root", r"D:\Data", indexed_files=12),
                WatchedFolder(
                    folder_id="child",
                    folder_path=r"D:\Data\Legal",
                    is_active=False,
                    include_patterns=("*.pdf", "*.docx"),
                    exclude_patterns=("*.bak",),
                    indexed_files=4,
                ),
            ]
        )

        rendered = self.environment.get_template(
            "admin/partials/watched_folder_list.html"
        ).render(folders=folders, error="")

        self.assertIn("Indexed files", rendered)
        self.assertIn(">16<", rendered)
        self.assertIn("Indexed files", rendered)
        self.assertIn("D:\\Data\\Legal", rendered)
        self.assertIn("Disabled", rendered)
        self.assertIn("*.pdf, *.docx", rendered)
        self.assertIn("*.bak", rendered)
        self.assertIn("padding-left: 1.5rem", rendered)
        self.assertIn('href="/admin/indexing#folder-job-root"', rendered)
        self.assertIn('href="/admin/indexing#folder-job-child"', rendered)
        self.assertEqual(rendered.count('>Index tasks</a>'), 2)
        self.assertNotIn(
            "/admin/indexing/reindex/update?folder_id=root", rendered
        )
        self.assertNotIn(
            "/admin/indexing/reindex/full?folder_id=root", rendered
        )

    def test_watched_folder_page_explains_storage_sources(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN render() runs.
        THEN 'hx-get="/admin/storage-sources/list"' appears in shell and
          'hx-trigger="load"' appears in shell.
        """
        shell = self.environment.get_template("admin/watched_folders.html").render()
        self.assertIn('hx-get="/admin/storage-sources/list"', shell)
        self.assertIn('hx-trigger="load"', shell)
        self.assertIn('Loading locations', shell)
        self.assertNotIn('Finance share', shell)
        self.assertIn('Add location', shell)
        self.assertIn('/admin/storage-sources/new', shell)
        self.assertIn('Available locations', shell)
        rendered = self.environment.get_template("admin/partials/storage_source_list.html").render(
            sources=(StorageSourceResult(
                source_id="source-1",
                display_name="Finance share",
                source_type="smb",
                source_location="//fileserver/finance",
                watched_folder_count=2,
                health_status="healthy",
                health_message=None,
            ),),
            available_folders=(
                AvailableSourceFolder(
                    relative_path="Finance",
                    host_path=r"D:\python\testdata\Finance",
                ),
            ),
            discovery_error="",
        )

        self.assertIn("Finance share", rendered)
        self.assertIn("Windows/SMB share", rendered)
        self.assertIn("//fileserver/finance", rendered)
        self.assertIn("Status: Connected", rendered)
        self.assertIn("/admin/folders/list?source_id=source-1", rendered)
        self.assertIn('id="folder-list-source-1"', rendered)
        self.assertIn('id="location-source-1"', rendered)
        self.assertNotIn(
            "/admin/indexing/reindex/update?source_id=source-1", rendered
        )
        self.assertNotIn(
            "/admin/indexing/reindex/full?source_id=source-1", rendered
        )
        self.assertNotIn("finance ·", rendered)

    def test_add_watched_root_dialog_only_supports_native_sources(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN render() runs.
        THEN add watched root dialog only supports native sources.
        """
        rendered = self.environment.get_template(
            "admin/partials/add_storage_source_dialog.html"
        ).render(
            values=SimpleNamespace(
                display_name="",
                source_type="smb",
                source_location="",
                auth_mode="password",
                secret_reference="",
            ),
            error="",
        )

        self.assertIn('value="smb"', rendered)
        self.assertIn('value="local_ntfs"', rendered)
        self.assertNotIn('value="nfs"', rendered)
        self.assertNotIn('name="secret_reference"', rendered)
        self.assertNotIn("Root key", rendered)
        self.assertNotIn('name="source_key"', rendered)
        self.assertIn('name="auth_mode" value="service_context"', rendered)
        self.assertIn('hx-post="/admin/storage-sources"', rendered)

    def test_folder_form_has_independent_include_and_exclude_controls(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN render() runs.
        THEN folder form has independent include and exclude controls.
        """
        rendered = self.environment.get_template(
            "admin/partials/watched_folder_form.html"
        ).render(
            values=WatchedFolder(
                folder_id="folder-id",
                folder_path="Legal/Contracts",
                is_active=True,
                include_patterns=("*.pdf",),
                exclude_patterns=("*.bak",),
                indexed_files=3,
            ),
            folder_id="folder-id",
            errors={},
            message="",
            deleted=False,
        )

        self.assertIn('name="include_patterns"', rendered)
        self.assertIn('name="exclude_patterns"', rendered)
        self.assertIn("Exclusions always win", rendered)
        self.assertIn("do not inherit", rendered)
        self.assertIn("subtree outside its parent scope", rendered)
        self.assertIn("path relative to the selected source", rendered)
        self.assertIn('name="source_id"', rendered)
        self.assertIn("Save and verify", rendered)
        self.assertIn("/admin/folders/folder-id/delete", rendered)
        self.assertIn('<dialog open', rendered)
        self.assertIn('hx-target="#folder-dialog-host"', rendered)
        self.assertIn("/admin/folders/dialog/close", rendered)

    def test_folder_form_identifies_source_root_and_available_folders(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN render() runs.
        THEN 'Local files' appears in rendered and 'value="Finance"' appears in
          rendered.
        """
        rendered = self.environment.get_template(
            "admin/partials/watched_folder_form.html"
        ).render(
            values=None,
            folder_id="",
            errors={},
            message="",
            deleted=False,
            sources=(SimpleNamespace(
                source_id="source-1",
                display_name="Local files",
                source_type="local_bind",
            ),),
            source_root=r"D:\python\testdata",
            available_folders=(
                AvailableSourceFolder(
                    relative_path="Finance",
                    host_path=r"D:\python\testdata\Finance",
                ),
            ),
            discovery_error="",
        )

        self.assertIn("Local files", rendered)
        self.assertIn('value="Finance"', rendered)
        self.assertIn("Available now: Finance", rendered)

    def test_unavailable_folder_error_is_actionable_and_hides_runtime_path(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN service._inspect_identity() runs.
        THEN unavailable folder error is actionable and hides runtime path.
        """
        def unavailable(_source_id: str, _relative_path: str):
            raise IndexingServiceError(
                "RokoRAG rejected the request: /data/rokorag/testdata/Finance was missing"
            )

        service = WatchedFolderService(
            "postgresql://test",
            unavailable,
            r"D:\python\testdata",
            lambda _source_id, _parent: (AvailableFolder(relative_path="Finance"),),
            lambda: (
                StorageSourceResult(
                    source_id="source-1",
                    source_type="local_bind",
                    display_name="Local files",
                    source_location=None,
                    watched_folder_count=1,
                    health_status="healthy",
                    health_message=None,
                ),
            ),
        )

        with self.assertRaises(WatchedFolderError) as raised:
            service._inspect_identity("source-1", "testdata/Finance")

        message = raised.exception.errors["folder_path"]
        self.assertIn(r"D:\python\testdata\testdata\Finance", message)
        self.assertIn('enter "Finance"', message)
        self.assertIn("restart the Docker services", message)
        self.assertNotIn("/data/rokorag", message)

    def test_detail_page_groups_extensions_without_content_or_vectors(self) -> None:
        """
        GIVEN the watched folder console fixtures used by this case.
        WHEN render() runs.
        THEN 'Files by extension' appears in rendered and '.pdf' appears in rendered.
        """
        rendered = self.environment.get_template(
            "admin/watched_folder_detail.html"
        ).render(
            folder=folder("root", "Legal", indexed_files=10),
            extensions=[
                ExtensionCount(".pdf", 7),
                ExtensionCount("(no extension)", 3),
            ],
            error="",
        )

        self.assertIn("Files by extension", rendered)
        self.assertIn(".pdf", rendered)
        self.assertIn("(no extension)", rendered)
        self.assertIn("70.0%", rendered)
        self.assertIn("Extracted text and vectors are never shown", rendered)

    def test_add_dialog_uses_a_source_bound_folder_tree(self) -> None:
        """
        GIVEN the watched folder console case configured with source.
        WHEN render() runs.
        THEN add dialog uses a source bound folder tree.
        """
        source = StorageSourceResult(
            source_id="source-1",
            display_name="Local files",
            source_type="local_bind",
            source_location=r"D:\python\testdata",
            watched_folder_count=1,
            health_status="healthy",
            health_message=None,
        )
        rendered = self.environment.get_template(
            "admin/partials/add_watched_folder_dialog.html"
        ).render(
            selected_source=source,
            values=SimpleNamespace(
                source_id="source-1",
                folder_path="",
                include_patterns="*",
                exclude_patterns="",
                is_active=True,
            ),
            available_folders=(
                AvailableSourceFolder("Finance", r"D:\python\testdata\Finance"),
            ),
            errors={},
            discovery_error="",
        )

        self.assertIn('role="tree"', rendered)
        self.assertIn('type="radio" name="folder_path" value="Finance"', rendered)
        self.assertIn("/admin/folders/tree?source_id=source-1", rendered)
        self.assertIn('type="hidden" name="source_id" value="source-1"', rendered)
        self.assertNotIn('type="text" name="folder_path"', rendered)
        self.assertIn('type="submit" disabled', rendered)
        self.assertEqual(rendered.count('data-folder-dismiss hx-get="/admin/folders/dialog/close"'), 2)


if __name__ == "__main__":
    unittest.main()
