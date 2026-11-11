# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import ipaddress
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import AsyncIterator, Protocol

import grpc
from grpc_health.v1 import health_pb2, health_pb2_grpc

from rokorag.native.v1 import (
    agent_control_pb2,
    agent_control_pb2_grpc,
    common_pb2,
    storage_data_pb2,
    storage_data_pb2_grpc,
)

logger = logging.getLogger(__name__)

AGENT_CONTROL_SERVICE = "rokorag.native.v1.AgentControl"


@dataclass(frozen=True, slots=True)
class NativeAgentInfo:
    agent_instance_id: str
    host_platform: str
    contract_version: str
    capabilities: tuple[str, ...]
    server_time: datetime


@dataclass(frozen=True, slots=True)
class NativeStorageSource:
    source_id: str
    display_name: str
    kind: str
    state: str
    health_reason: str
    configuration_revision: int
    mount_generation: str
    case_sensitive: bool
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class NativeFileChange:
    agent_instance_id: str
    stream_id: str
    sequence: int
    source_id: str
    relative_path: str
    event_class: str
    reconciliation_required: bool
    observed_at: datetime


class NativeAgentClient(Protocol):
    """Read-only Docker workload contract with the native Agent."""

    async def check_health(self) -> str: ...

    async def get_agent_info(self) -> NativeAgentInfo | None: ...

    async def list_sources(self) -> tuple[NativeStorageSource, ...]: ...

    def watch_file_changes(self, source_id: str) -> AsyncIterator[NativeFileChange]: ...


class DisabledNativeAgentClient:
    async def check_health(self) -> str:
        return "disabled"

    async def get_agent_info(self) -> NativeAgentInfo | None:
        return None

    async def list_sources(self) -> tuple[NativeStorageSource, ...]:
        return ()

    async def watch_file_changes(self, source_id: str) -> AsyncIterator[NativeFileChange]:
        if False:
            yield NativeFileChange("", "", 0, source_id, ".", "reconcile", True, utc_now())


class LoggingNativeAgentClient:
    """Boundary proof used when no authenticated transport is configured."""

    async def check_health(self) -> str:
        logger.info("native_agent_call operation=HealthCheck adapter=logging")
        return "unknown"

    async def get_agent_info(self) -> NativeAgentInfo | None:
        logger.info("native_agent_call operation=GetAgentInfo adapter=logging")
        return None

    async def list_sources(self) -> tuple[NativeStorageSource, ...]:
        logger.info("native_agent_call operation=ListSources adapter=logging")
        return ()

    async def watch_file_changes(self, source_id: str) -> AsyncIterator[NativeFileChange]:
        logger.info("native_agent_call operation=WatchFileChanges adapter=logging source_id=%s", source_id)
        if False:
            yield NativeFileChange("", "", 0, source_id, ".", "reconcile", True, utc_now())


class GrpcNativeAgentClient:
    """Client for the private application gateway; Envoy owns the Native credential."""

    def __init__(self, address: str, timeout_seconds: float = 5.0) -> None:
        _require_gateway_address(address)
        self.address = address
        self.timeout_seconds = timeout_seconds

    def _channel(self) -> grpc.aio.Channel:
        # gRPC otherwise derives an HTTP/2 authority from the Unix socket path.
        # Kestrel requires a valid host authority on the TLS backend connection.
        options = (("grpc.default_authority", "localhost"),) if self.address.startswith("unix:") else ()
        return grpc.aio.insecure_channel(self.address, options=options)

    async def check_health(self) -> str:
        async with self._channel() as channel:
            response = await health_pb2_grpc.HealthStub(channel).Check(
                health_pb2.HealthCheckRequest(service=AGENT_CONTROL_SERVICE),
                timeout=self.timeout_seconds,
            )
        return health_pb2.HealthCheckResponse.ServingStatus.Name(response.status)

    async def get_agent_info(self) -> NativeAgentInfo:
        async with self._channel() as channel:
            response = await agent_control_pb2_grpc.AgentControlStub(
                channel
            ).GetAgentInfo(common_pb2.Empty(), timeout=self.timeout_seconds)
        return NativeAgentInfo(
            agent_instance_id=response.agent_instance_id,
            host_platform=response.host_platform,
            contract_version=response.contract_version,
            capabilities=tuple(response.capabilities),
            server_time=response.server_time.ToDatetime(tzinfo=timezone.utc),
        )

    async def list_sources(self) -> tuple[NativeStorageSource, ...]:
        async with self._channel() as channel:
            response = await agent_control_pb2_grpc.AgentControlStub(
                channel
            ).ListSources(
                agent_control_pb2.ListSourcesRequest(include_removed=False),
                timeout=self.timeout_seconds,
            )
        return tuple(
            NativeStorageSource(
                source_id=source.source_id,
                display_name=source.display_name,
                kind=common_pb2.SourceKind.Name(source.kind),
                state=common_pb2.SourceState.Name(source.state),
                health_reason=source.health_reason,
                configuration_revision=source.configuration_revision,
                mount_generation=source.mount_generation,
                case_sensitive=source.case_sensitive,
                observed_at=source.observed_at.ToDatetime(tzinfo=timezone.utc),
            )
            for source in response.sources
        )

    async def watch_file_changes(self, source_id: str) -> AsyncIterator[NativeFileChange]:
        async with self._channel() as channel:
            stream = storage_data_pb2_grpc.StorageDataStub(channel).WatchFileChanges(
                storage_data_pb2.WatchFileChangesRequest(source_id=source_id)
            )
            async for response in stream:
                if response.path.source_id != source_id:
                    raise RuntimeError("Native Agent change stream returned a mismatched source UUID.")
                yield NativeFileChange(
                    agent_instance_id=response.agent_instance_id,
                    stream_id=response.stream_id,
                    sequence=int(response.sequence),
                    source_id=response.path.source_id,
                    relative_path=response.path.value,
                    event_class=response.event_class,
                    reconciliation_required=bool(response.reconciliation_required),
                    observed_at=(
                        response.observed_at.ToDatetime(tzinfo=timezone.utc)
                        if response.HasField("observed_at")
                        else utc_now()
                    ),
                )


def native_agent_client_from_environment() -> NativeAgentClient:
    mode = os.environ.get("NATIVE_AGENT_CLIENT_MODE", "disabled").strip().lower()
    if mode == "disabled":
        return DisabledNativeAgentClient()
    if mode == "logging":
        return LoggingNativeAgentClient()
    if mode == "grpc":
        address = os.environ.get("NATIVE_AGENT_GRPC_ADDRESS", "127.0.0.1:7445")
        timeout = float(os.environ.get("NATIVE_AGENT_GRPC_TIMEOUT_SECONDS", "5"))
        return GrpcNativeAgentClient(address, timeout)
    raise RuntimeError(f"Unsupported native Agent client mode: {mode}")


async def exercise_native_agent_boundary(client: NativeAgentClient) -> None:
    """Probe the Docker-facing contract without blocking workload startup."""

    try:
        health = await client.check_health()
        info = await client.get_agent_info()
        sources = await client.list_sources()
    except grpc.RpcError as error:
        status = error.code()
        logger.warning(
            "native_agent_startup_unavailable status=%s",
            status.name if status is not None else "UNKNOWN",
        )
        return
    logger.info(
        "native_agent_startup_complete health=%s agent_instance_id=%s source_count=%d",
        health,
        info.agent_instance_id if info is not None else "unavailable",
        len(sources),
    )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _require_gateway_address(address: str) -> None:
    # Only the installer-managed gateway or a local development proxy is allowed.
    if address == "native-gateway:7445":
        return
    if address == "unix:/run/rokorag-agent/agent.sock":
        return
    host, separator, port = address.rpartition(":")
    if not separator or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError("Native Agent gRPC address must be a loopback host and port.")
    normalized_host = host.strip("[]").casefold()
    if normalized_host == "localhost":
        return
    try:
        if ipaddress.ip_address(normalized_host).is_loopback:
            return
    except ValueError:
        pass
    raise ValueError("Native Agent gRPC address must use native-gateway:7445 or be loopback-only.")
