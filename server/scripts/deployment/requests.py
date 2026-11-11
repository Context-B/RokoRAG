# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Command inputs shared by CLI adapters and installation handoff."""
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class DeploymentRequest:
    operation: str
    config: Path
    setting: str | None = None
    timeout: int = 900
    rebuild: bool = False
    verbose: bool = False
    yes: bool = False
    chat_auth: str | None = None
    chat_identity: str | None = None
    native_endpoint: str | None = None
    native_integration: Literal['saved', 'enable'] = 'saved'


@dataclass(frozen=True)
class InstallRequest:
    config: Path
    layout: str | None = None
    role: str | None = None
    native_runtime: str = 'development-process'
    native_app: Path | None = None
    native_management_url: str = 'https://localhost:7443'
    native_pairing_url: str | None = None
    timeout: int = 900
    plan: bool = False
    yes: bool = False
    chat_auth: str | None = None
    chat_identity: str | None = None
    native_endpoint: str | None = None
