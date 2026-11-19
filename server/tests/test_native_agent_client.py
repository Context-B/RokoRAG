# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import grpc

from app.integrations.native_agent import (
    DisabledNativeAgentClient,
    GrpcNativeAgentClient,
    LoggingNativeAgentClient,
    exercise_native_agent_boundary,
    native_agent_client_from_environment,
)


class NativeAgentClientTests(unittest.IsolatedAsyncioTestCase):
    def test_defaults_to_disabled(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN native_agent_client_from_environment() runs.
        THEN the assertions verify defaults to disabled.
        """
        with patch.dict(os.environ, {}, clear=True):
            client = native_agent_client_from_environment()

        self.assertIsInstance(client, DisabledNativeAgentClient)

    def test_selects_logging_adapter(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN native_agent_client_from_environment() runs.
        THEN selects logging adapter.
        """
        with patch.dict(os.environ, {"NATIVE_AGENT_CLIENT_MODE": "logging"}):
            client = native_agent_client_from_environment()

        self.assertIsInstance(client, LoggingNativeAgentClient)

    def test_rejects_unknown_adapter(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN native_agent_client_from_environment() runs.
        THEN the assertions verify rejects unknown adapter.
        """
        with patch.dict(os.environ, {"NATIVE_AGENT_CLIENT_MODE": "other"}):
            with self.assertRaisesRegex(RuntimeError, "Unsupported native Agent"):
                native_agent_client_from_environment()

    def test_selects_loopback_grpc_adapter(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN native_agent_client_from_environment() runs.
        THEN selects loopback grpc adapter.
        """
        with patch.dict(
            os.environ,
            {
                "NATIVE_AGENT_CLIENT_MODE": "grpc",
                "NATIVE_AGENT_GRPC_ADDRESS": "127.0.0.1:7445",
            },
        ):
            client = native_agent_client_from_environment()

        self.assertIsInstance(client, GrpcNativeAgentClient)

    def test_grpc_adapter_rejects_non_loopback_listener(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN grpc adapter rejects non loopback listener.
        """
        with self.assertRaisesRegex(ValueError, "loopback-only"):
            GrpcNativeAgentClient("native-agent-gateway:8443")

    def test_grpc_adapter_accepts_private_swarm_socket(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN grpc adapter accepts private swarm socket.
        """
        self.assertIsInstance(
            GrpcNativeAgentClient("unix:/run/rokorag-agent/agent.sock"),
            GrpcNativeAgentClient,
        )

    def test_grpc_adapter_accepts_single_application_gateway(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN _channel() runs.
        THEN grpc adapter accepts single application gateway.
        """
        with patch('shared.native_agent.grpc.aio.insecure_channel') as channel:
            GrpcNativeAgentClient('native-gateway:7445')._channel()
        channel.assert_called_once_with('native-gateway:7445', options=())

    def test_grpc_adapter_rejects_arbitrary_unix_sockets(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN grpc adapter rejects arbitrary unix sockets.
        """
        for address in ("unix:/tmp/agent.sock", "unix:relative.sock", "unix:/run/rokorag-agent/../agent.sock"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                GrpcNativeAgentClient(address)

    def test_unix_proxy_channel_uses_valid_http_authority(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN _channel() runs.
        THEN unix proxy channel uses valid HTTP authority.
        """
        with patch("shared.native_agent.grpc.aio.insecure_channel") as channel:
            GrpcNativeAgentClient("unix:/run/rokorag-agent/agent.sock")._channel()
        channel.assert_called_once_with(
            "unix:/run/rokorag-agent/agent.sock",
            options=(("grpc.default_authority", "localhost"),),
        )

    async def test_logging_adapter_exercises_read_only_contract(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN exercise_native_agent_boundary() runs.
        THEN 'operation=HealthCheck' appears in combined and 'operation=GetAgentInfo'
          appears in combined.
        """
        with self.assertLogs("shared.native_agent", level="INFO") as captured:
            await exercise_native_agent_boundary(LoggingNativeAgentClient())

        combined = "\n".join(captured.output)
        self.assertIn("operation=HealthCheck", combined)
        self.assertIn("operation=GetAgentInfo", combined)
        self.assertIn("operation=ListSources", combined)
        self.assertIn("source_count=0", combined)

    async def test_unavailable_gateway_does_not_stop_workload_startup(self) -> None:
        """
        GIVEN the native agent client fixtures used by this case.
        WHEN exercise_native_agent_boundary() runs.
        THEN unavailable gateway does not stop workload startup.
        """
        with self.assertLogs("shared.native_agent", level="WARNING") as captured:
            await exercise_native_agent_boundary(_UnavailableNativeAgentClient())

        self.assertIn("status=UNAVAILABLE", "\n".join(captured.output))


class _UnavailableRpcError(grpc.RpcError):
    def code(self) -> grpc.StatusCode:
        return grpc.StatusCode.UNAVAILABLE


class _UnavailableNativeAgentClient:
    async def check_health(self) -> str:
        raise _UnavailableRpcError()

    async def get_agent_info(self):
        raise AssertionError("health failure should end the startup probe")

    async def list_sources(self):
        raise AssertionError("health failure should end the startup probe")
