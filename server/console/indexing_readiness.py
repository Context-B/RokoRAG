# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Actionable, preflight reasons a watched folder cannot start an indexing job."""

from __future__ import annotations

from console.services.indexing_service import StorageSourceResult


def indexing_blockers(folder: dict, source: StorageSourceResult | None, *,
                     embedding_ready: bool, embedding_status_unknown: bool = False) -> list[dict[str, str]]:
    blockers = []
    if not embedding_ready:
        blockers.append({
            'message': ('Embedding setup could not be checked.' if embedding_status_unknown else
                        'No active embedding profile is configured.'),
            'href': '/admin/ai?tab=embeddings', 'link_text': 'Configure embeddings',
        })
    if not folder.get('folder_enabled', folder.get('is_active', False)):
        blockers.append({
            'message': 'This watched folder is disabled.',
            'href': f"/admin/folders?edit_folder={folder['folder_id']}",
            'link_text': 'Enable watched folder',
        })

    source_id = folder.get('source_id')
    location_href = f'/admin/folders#location-{source_id}' if source_id else '/admin/folders'
    if source is None:
        message = 'Location status is unavailable. Check the location before starting a job.'
    elif source.lifecycle == 'Inactive':
        message = 'The location is disabled.'
    elif source.lifecycle == 'Pending':
        message = 'The location is still checking connectivity.'
    elif source.lifecycle in {'Disconnected', 'Failed'} or source.health_status != 'healthy' or not source.can_browse:
        message = source.health_message or 'The location is not currently accessible.'
    else:
        message = ''
    if message:
        blockers.append({'message': message, 'href': location_href,
                         'link_text': 'Open location settings'})
    return blockers
