# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Respond to Native's pending configuration request using existing RokoRAG pushes."""
import json
from pathlib import Path
from uuid import UUID

import psycopg

from app.core.config import settings
from app.services.native_configuration import configure_chat, hydrate_roots
from shared.native_enrollment import EnrollmentError as PairingError


def recovery_status(client):
    status, raw = client.exchange('GET', '/controller/v1/storage-sources/recovery')
    if status != 200:
        raise PairingError('NATIVE_RECOVERY_HTTP_' + str(status))
    try:
        result = json.loads(raw)
        if (not isinstance(result, dict) or not UUID(result['bootId']).int
                or type(result['configurationRequired']) is not bool
                or type(result['hydrated']) is not bool
                or not isinstance(result['required'], list)
                or any(value not in ('roots', 'chat') for value in result['required'])
                or result['configurationRequired'] != bool(result['required'])):
            raise ValueError()
    except (ValueError, TypeError, KeyError, AttributeError):
        raise PairingError('NATIVE_RECOVERY_RESPONSE_INVALID') from None
    return result


class NativeRecovery:
    def __init__(self, chat_configuration, connect=None, runtime_file=None, mcp_enabled=False):
        self.chat_configuration = chat_configuration
        self.connect = connect or (lambda: psycopg.connect(settings.database_url))
        self.boot_id = None
        self.runtime_file = runtime_file
        self.mcp_enabled = mcp_enabled
        self.applied = None
        self.direct_applied = None

    def synchronize(self, client):
        if not self.runtime_file:
            return self._synchronize(client, self.chat_configuration)
        from shared.claude_runtime import resolve, publish, report, configuration_lock
        from shared import openai_runtime
        openai_path = str(Path(self.runtime_file).with_name('openai.json'))
        identity = None
        openai_identity = None
        try:
            with self.connect() as connection:
                with configuration_lock(connection):
                    desired, identity = resolve(connection, self.chat_configuration, self.mcp_enabled)
                    direct_defaults = desired.pop('direct', None)
                    desired, openai_identity = openai_runtime.resolve(
                        connection, desired, self.mcp_enabled)
                    if self.applied != desired:
                        publish(self.runtime_file)
                        openai_runtime.publish(openai_path)
                    changed = self._synchronize(client, desired)
                    current, current_identity = resolve(connection, self.chat_configuration, self.mcp_enabled)
                    current.pop('direct', None)
                    current, current_openai_identity = openai_runtime.resolve(
                        connection, current, self.mcp_enabled)
                    if (current, current_identity) != (desired, identity):
                        raise PairingError('CHAT_CONFIGURATION_CHANGED_RETRY')
                    if current_openai_identity != openai_identity:
                        raise PairingError('CHAT_CONFIGURATION_CHANGED_RETRY')
                    report(connection, identity, desired['claude']['mode'] != 'disabled')
                    publish(self.runtime_file, desired, identity)
                    openai_runtime.report(connection, openai_identity, desired['mode'] != 'disabled')
                    openai_runtime.publish(openai_path, desired, openai_identity)
                    if direct_defaults is not None:
                        from shared import direct_mcp
                        path = str(Path(self.runtime_file).with_name('direct.json'))
                        direct, revision = direct_mcp.resolve(connection, direct_defaults, self.mcp_enabled)
                        try:
                            if self.direct_applied != direct or changed:
                                direct_mcp.publish(path)
                                configure_chat(client, direct, '/direct')
                                self.direct_applied = direct
                            again, again_revision = direct_mcp.resolve(connection, direct_defaults, self.mcp_enabled)
                            if (again, again_revision) != (direct, revision):
                                raise PairingError('DIRECT_CONFIGURATION_CHANGED_RETRY')
                            connection.execute('UPDATE ai.direct_mcp SET runtime_revision=%s,runtime_heartbeat=now(),runtime_message=\'\' WHERE singleton AND revision=%s', (revision, revision))
                            direct_mcp.publish(path, direct, revision)
                        except Exception:
                            self.direct_applied = None
                            direct_mcp.publish(path)
                            connection.execute('UPDATE ai.direct_mcp SET runtime_revision=NULL,runtime_message=%s WHERE singleton',
                                ('Direct MCP is unavailable. Check direct-access identity settings, Native connectivity and matching Native/Docker versions; retrying automatically.',))
            return changed
        except Exception:
            publish(self.runtime_file)
            openai_runtime.publish(openai_path)
            if 'direct' in self.chat_configuration:
                from shared import direct_mcp
                direct_mcp.publish(str(Path(self.runtime_file).with_name('direct.json')))
                self.direct_applied = None
                try:
                    with self.connect() as connection:
                        connection.execute('UPDATE ai.direct_mcp SET runtime_revision=NULL,runtime_message=%s WHERE singleton',
                            ('Native configuration could not be applied. Check the Windows Native app, pairing and network connectivity; retrying automatically.',))
                except Exception:
                    pass  # Preserve the original recovery failure if the database is unavailable.
            self.applied = None
            if identity:
                try:
                    with self.connect() as connection:
                        report(connection, identity, False, 'Native has not acknowledged this configuration. Check Native connectivity; retrying automatically.')
                except Exception:
                    pass  # Original error remains the actionable worker failure.
            if openai_identity:
                try:
                    with self.connect() as connection:
                        openai_runtime.report(connection, openai_identity, False,
                            'Native has not acknowledged this configuration. Check Native connectivity; retrying automatically.')
                except Exception:
                    pass
            raise

    def _synchronize(self, client, desired):
        # Reassert
        # roots/chat on a RokoRAG worker start as well as on Native's own request.
        request = recovery_status(client)
        changed = self.boot_id != request['bootId'] or request['configurationRequired'] or self.applied != desired
        if changed:
            with self.connect() as connection:
                hydrate_roots(connection, client)
            configure_chat(client, desired)
            acknowledged = recovery_status(client)
            if (acknowledged['bootId'] != request['bootId']
                    or acknowledged['configurationRequired'] or not acknowledged['hydrated']):
                raise PairingError('NATIVE_RECOVERY_NOT_READY')
            self.boot_id = request['bootId']
            self.applied = desired
        elif not request['hydrated']:
            raise PairingError('NATIVE_RECOVERY_NOT_READY')
        return changed
