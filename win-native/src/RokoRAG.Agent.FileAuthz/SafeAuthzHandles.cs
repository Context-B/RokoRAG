// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Microsoft.Win32.SafeHandles;

namespace RokoRAG.Agent.FileAuthz;

internal sealed class SafeAuthzResourceManager : SafeHandleZeroOrMinusOneIsInvalid
{
    public SafeAuthzResourceManager() : base(ownsHandle: true) { }

    protected override bool ReleaseHandle() => WindowsAuthz.AuthzFreeResourceManager(handle);
}

internal sealed class SafeAuthzClientContext : SafeHandleZeroOrMinusOneIsInvalid
{
    public SafeAuthzClientContext() : base(ownsHandle: true) { }

    protected override bool ReleaseHandle() => WindowsAuthz.AuthzFreeContext(handle);
}
