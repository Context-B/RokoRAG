# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Read-only progress for the dashboard's initial setup checklist."""

from __future__ import annotations

import os
from dataclasses import dataclass

import psycopg
from shared.backup_client import call as backup_status


class SetupChecklistError(RuntimeError):
    """The checklist state could not be read."""


@dataclass(frozen=True, slots=True)
class SetupStep:
    label: str
    href: str
    optional: bool = False


class SetupChecklistService:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    @classmethod
    def from_environment(cls) -> SetupChecklistService:
        return cls(os.environ['DATABASE_URL'])

    def remaining_steps(self) -> list[SetupStep]:
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        SELECT
                          EXISTS (SELECT 1 FROM crawl.folders f
                                  JOIN crawl.storage_sources s ON s.id = f.source_id
                                  WHERE f.is_active AND s.is_active),
                          EXISTS (SELECT 1 FROM ai.embedding_profiles
                                  WHERE is_default AND is_active),
                          EXISTS (SELECT 1 FROM indexing.bulk_index_jobs
                                  WHERE folder_id IS NOT NULL AND (
                                    status = 'completed' OR (
                                      status = 'failed' AND failed_count > 0
                                      AND error_message IS NULL
                                      AND discovery_completed_at IS NOT NULL
                                      AND completed_count >= upsert_count + delete_count
                                    )
                                  )),
                          (EXISTS (SELECT 1 FROM ai.chat_clients)
                           OR EXISTS (SELECT 1 FROM ai.local_claude_setup)
                           OR EXISTS (SELECT 1 FROM ai.local_chatgpt_setup))
                    """)
                    status = cursor.fetchone()
        except psycopg.Error as error:
            raise SetupChecklistError('Setup status is unavailable. Refresh the dashboard to try again.') from error
        if status is None:
            raise SetupChecklistError('Setup status is unavailable. Refresh the dashboard to try again.')
        steps = (
            SetupStep('Configure watched folders', '/admin/folders'),
            SetupStep('Configure indexing model', '/admin/ai?tab=embeddings'),
            SetupStep('Run the first Sync', '/admin/indexing'),
            SetupStep('Configure chat client', '/admin/chat-clients', optional=True),
        )
        remaining = [step for complete, step in zip(status, steps, strict=True) if not complete]
        try:
            protected = backup_status('status').get('protected') is True
        except (OSError, ValueError):
            protected = False
        if not protected:
            remaining.append(SetupStep('Configure and verify database recovery', '/services/backups'))
        return remaining
