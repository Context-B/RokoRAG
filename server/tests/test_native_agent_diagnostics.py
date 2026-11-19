# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from console.services.native_agent_diagnostics_service import (
    NativeAgentDiagnosticsService,
)
from shared.native_agent import NativeAgentInfo, NativeStorageSource


class NativeAgentDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_reports_authenticated_compatible_agent(self) -> None:
        """
        GIVEN the native agent diagnostics case configured with now and source.
        WHEN service.check() runs.
        THEN result.status equals 'connected' and result.health equals 'SERVING'.
        """
        now = datetime.now(timezone.utc)
        source = NativeStorageSource(
            source_id="e0f30d40-d2e4-4fb0-a783-a190bd79dcaa",
            display_name="Research",
            kind="SOURCE_KIND_SMB",
            state="SOURCE_STATE_HEALTHY",
            health_reason="",
            configuration_revision=2,
            mount_generation="opaque",
            case_sensitive=False,
            observed_at=now,
        )
        service = NativeAgentDiagnosticsService(
            _FakeClient(
                NativeAgentInfo(
                    agent_instance_id="f1969982-d379-44bd-beaa-a03464089b80",
                    host_platform="windows",
                    contract_version="rokorag.native.v1",
                    capabilities=("agent-control",),
                    server_time=now,
                ),
                (source,),
            )
        )

        result = await service.check()

        self.assertEqual(result.status, "connected")
        self.assertEqual(result.health, "SERVING")
        self.assertEqual(result.sources, (source,))

    async def test_reports_contract_mismatch_as_degraded(self) -> None:
        """
        GIVEN the native agent diagnostics case configured with now.
        WHEN service.check() runs.
        THEN result.status equals 'degraded' and result.failure_stage equals 'contract
          compatibility'.
        """
        now = datetime.now(timezone.utc)
        service = NativeAgentDiagnosticsService(
            _FakeClient(
                NativeAgentInfo(
                    agent_instance_id="f1969982-d379-44bd-beaa-a03464089b80",
                    host_platform="windows",
                    contract_version="rokorag.native.v2",
                    capabilities=(),
                    server_time=now,
                ),
                (),
            )
        )

        result = await service.check()

        self.assertEqual(result.status, "degraded")
        self.assertEqual(result.failure_stage, "contract compatibility")


class _FakeClient:
    def __init__(
        self,
        info: NativeAgentInfo,
        sources: tuple[NativeStorageSource, ...],
    ) -> None:
        self.info = info
        self.sources = sources

    async def check_health(self) -> str:
        return "SERVING"

    async def get_agent_info(self) -> NativeAgentInfo:
        return self.info

    async def list_sources(self) -> tuple[NativeStorageSource, ...]:
        return self.sources
