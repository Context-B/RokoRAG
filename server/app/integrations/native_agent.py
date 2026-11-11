# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Compatibility import for the shared Native Agent client."""

from shared.native_agent import (  # noqa: F401
    DisabledNativeAgentClient,
    GrpcNativeAgentClient,
    LoggingNativeAgentClient,
    NativeAgentClient,
    NativeAgentInfo,
    NativeFileChange,
    NativeStorageSource,
    exercise_native_agent_boundary,
    native_agent_client_from_environment,
)

__all__ = [
    "DisabledNativeAgentClient",
    "GrpcNativeAgentClient",
    "LoggingNativeAgentClient",
    "NativeAgentClient",
    "NativeAgentInfo",
    "NativeFileChange",
    "NativeStorageSource",
    "exercise_native_agent_boundary",
    "native_agent_client_from_environment",
]
