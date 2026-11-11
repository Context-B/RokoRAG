# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from time import perf_counter

import grpc

from shared.native_agent import (
    AGENT_CONTROL_SERVICE,
    NativeAgentClient,
    NativeAgentInfo,
    NativeStorageSource,
    native_agent_client_from_environment,
    utc_now,
)

EXPECTED_CONTRACT_VERSION = "rokorag.native.v1"


@dataclass(frozen=True, slots=True)
class NativeAgentDiagnostic:
    status: str
    health: str
    checked_at: datetime
    latency_ms: int
    info: NativeAgentInfo | None = None
    sources: tuple[NativeStorageSource, ...] = ()
    clock_skew_seconds: int | None = None
    failure_stage: str = ""
    error: str = ""


class NativeAgentDiagnosticsService:
    def __init__(self, client: NativeAgentClient) -> None:
        self.client = client

    @classmethod
    def from_environment(cls) -> NativeAgentDiagnosticsService:
        return cls(native_agent_client_from_environment())

    async def check(self) -> NativeAgentDiagnostic:
        started = perf_counter()
        checked_at = utc_now()
        stage = "gRPC health"
        try:
            health = await self.client.check_health()
            stage = "Agent handshake"
            info = await self.client.get_agent_info()
            stage = "source discovery"
            sources = await self.client.list_sources()
        except grpc.aio.AioRpcError as error:
            return NativeAgentDiagnostic(
                status="unavailable",
                health="unavailable",
                checked_at=checked_at,
                latency_ms=_elapsed_ms(started),
                failure_stage=_rpc_failure_stage(stage, error.code()),
                error=_safe_rpc_message(error.code()),
            )
        except (OSError, RuntimeError, ValueError) as error:
            return NativeAgentDiagnostic(
                status="unavailable",
                health="unavailable",
                checked_at=checked_at,
                latency_ms=_elapsed_ms(started),
                failure_stage="client configuration",
                error=str(error),
            )

        if info is None:
            return NativeAgentDiagnostic(
                status="unavailable",
                health=health,
                checked_at=checked_at,
                latency_ms=_elapsed_ms(started),
                failure_stage="Agent handshake",
                error="The Native Agent did not return its identity.",
            )

        clock_skew = round((info.server_time - checked_at).total_seconds())
        compatible = info.contract_version == EXPECTED_CONTRACT_VERSION
        serving = health == "SERVING"
        return NativeAgentDiagnostic(
            status="connected" if compatible and serving else "degraded",
            health=health,
            checked_at=checked_at,
            latency_ms=_elapsed_ms(started),
            info=info,
            sources=sources,
            clock_skew_seconds=clock_skew,
            failure_stage="" if compatible else "contract compatibility",
            error="" if compatible else (
                f"Expected {EXPECTED_CONTRACT_VERSION}; Agent reported "
                f"{info.contract_version or 'no version'}."
            ),
        )


def _elapsed_ms(started: float) -> int:
    return max(0, round((perf_counter() - started) * 1000))


def _rpc_failure_stage(stage: str, code: grpc.StatusCode) -> str:
    if code == grpc.StatusCode.PERMISSION_DENIED:
        return "workload authorization"
    if code in {grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.UNAUTHENTICATED}:
        return "SPIFFE gateway or transport"
    if code == grpc.StatusCode.DEADLINE_EXCEEDED:
        return f"{stage} timeout"
    if code == grpc.StatusCode.UNIMPLEMENTED:
        return "contract compatibility"
    return stage


def _safe_rpc_message(code: grpc.StatusCode) -> str:
    messages = {
        grpc.StatusCode.PERMISSION_DENIED: (
            "The authenticated workload is not authorized for AgentControl."
        ),
        grpc.StatusCode.UNAUTHENTICATED: (
            "The gateway could not authenticate the workload or Native Agent."
        ),
        grpc.StatusCode.UNAVAILABLE: (
            "The SPIFFE gateway or Native Agent is unavailable."
        ),
        grpc.StatusCode.DEADLINE_EXCEEDED: "The Native Agent check timed out.",
        grpc.StatusCode.UNIMPLEMENTED: (
            f"The peer does not implement {AGENT_CONTROL_SERVICE}."
        ),
    }
    return messages.get(code, f"The Native Agent call failed with {code.name}.")
