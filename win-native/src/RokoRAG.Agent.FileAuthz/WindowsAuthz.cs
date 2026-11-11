// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.ComponentModel;
using System.Runtime.InteropServices;

namespace RokoRAG.Agent.FileAuthz;

internal static class WindowsAuthz
{
    [DllImport("authz.dll", EntryPoint = "AuthzInitializeContextFromToken", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool AuthzInitializeContextFromToken(uint flags,
        Microsoft.Win32.SafeHandles.SafeAccessTokenHandle token, SafeAuthzResourceManager manager,
        IntPtr expiration, Luid identifier, IntPtr arguments, out SafeAuthzClientContext context);

    internal static SafeAuthzClientContext InitializeContextFromToken(SafeAuthzResourceManager manager,
        Microsoft.Win32.SafeHandles.SafeAccessTokenHandle token)
    {
        if (!AuthzInitializeContextFromToken(0, token, manager, IntPtr.Zero, default, IntPtr.Zero, out var context))
            throw new Win32Exception(Marshal.GetLastWin32Error(), "AuthzInitializeContextFromToken failed.");
        return context;
    }
    private const uint AuthzRmFlagNoAudit = 0x1;

    [DllImport("authz.dll", EntryPoint = "AuthzInitializeResourceManager", CharSet = CharSet.Unicode, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool AuthzInitializeResourceManager(
        uint flags, IntPtr accessCheck, IntPtr computeDynamicGroups, IntPtr freeDynamicGroups,
        string? name, out SafeAuthzResourceManager resourceManager);

    [DllImport("authz.dll", EntryPoint = "AuthzFreeResourceManager", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    internal static extern bool AuthzFreeResourceManager(IntPtr resourceManager);

    [DllImport("authz.dll", EntryPoint = "AuthzInitializeContextFromSid", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool AuthzInitializeContextFromSid(
        uint flags, IntPtr userSid, SafeAuthzResourceManager resourceManager,
        IntPtr expirationTime, Luid identifier, IntPtr dynamicGroupArgs,
        out SafeAuthzClientContext clientContext);

    [DllImport("authz.dll", EntryPoint = "AuthzFreeContext", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    internal static extern bool AuthzFreeContext(IntPtr clientContext);

    [DllImport("authz.dll", EntryPoint = "AuthzAccessCheck", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool AuthzAccessCheck(
        uint flags, SafeAuthzClientContext clientContext, in AuthzAccessRequest request,
        IntPtr auditEvent, IntPtr securityDescriptor, IntPtr optionalSecurityDescriptorArray,
        uint optionalSecurityDescriptorCount, ref AuthzAccessReply reply, IntPtr accessCheckResults);

    [DllImport("advapi32.dll", EntryPoint = "ConvertStringSidToSidW", CharSet = CharSet.Unicode, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool ConvertStringSidToSid(string stringSid, out IntPtr sid);

    [DllImport("kernel32.dll", EntryPoint = "LocalFree", SetLastError = true)]
    private static extern IntPtr LocalFree(IntPtr memory);

    [DllImport("advapi32.dll", EntryPoint = "GetNamedSecurityInfoW", CharSet = CharSet.Unicode)]
    private static extern uint GetNamedSecurityInfo(
        string objectName, uint objectType, uint securityInfo, IntPtr owner, IntPtr group,
        IntPtr dacl, IntPtr sacl, out IntPtr securityDescriptor);

    internal static SafeAuthzResourceManager InitializeResourceManager()
    {
        if (!AuthzInitializeResourceManager(AuthzRmFlagNoAudit, IntPtr.Zero, IntPtr.Zero,
                IntPtr.Zero, "RokoRAG.Native.FileAuthorization", out SafeAuthzResourceManager manager))
            throw new Win32Exception(Marshal.GetLastWin32Error(), "AuthzInitializeResourceManager failed.");
        return manager;
    }

    internal static SafeAuthzClientContext InitializeContextFromSid(
        SafeAuthzResourceManager resourceManager, string sid)
    {
        if (!ConvertStringSidToSid(sid, out IntPtr sidPointer))
            throw new Win32Exception(Marshal.GetLastWin32Error(), "The Windows SID is invalid.");
        try
        {
            if (!AuthzInitializeContextFromSid(0, sidPointer, resourceManager, IntPtr.Zero,
                    default, IntPtr.Zero, out SafeAuthzClientContext context))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "AuthzInitializeContextFromSid failed.");
            return context;
        }
        finally { _ = LocalFree(sidPointer); }
    }

    internal static uint ReadSecurityDescriptor(string path, out IntPtr descriptor) =>
        GetNamedSecurityInfo(path, 1, 0x00000001 | 0x00000004, IntPtr.Zero, IntPtr.Zero,
            IntPtr.Zero, IntPtr.Zero, out descriptor);

    internal static void FreeSecurityDescriptor(IntPtr descriptor)
    {
        if (descriptor != IntPtr.Zero) _ = LocalFree(descriptor);
    }

    internal static bool CheckAccess(SafeAuthzClientContext context, IntPtr descriptor,
        uint desiredAccess, out uint grantedAccess, out uint error)
    {
        AuthzAccessRequest request = new() { DesiredAccess = desiredAccess };
        IntPtr grantedBuffer = Marshal.AllocHGlobal(sizeof(uint));
        IntPtr errorBuffer = Marshal.AllocHGlobal(sizeof(uint));
        try
        {
            Marshal.WriteInt32(grantedBuffer, 0);
            Marshal.WriteInt32(errorBuffer, 0);
            AuthzAccessReply reply = new()
            {
                ResultListLength = 1,
                GrantedAccessMask = grantedBuffer,
                Error = errorBuffer
            };
            if (!AuthzAccessCheck(0, context, in request, IntPtr.Zero, descriptor,
                    IntPtr.Zero, 0, ref reply, IntPtr.Zero))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "AuthzAccessCheck failed.");
            grantedAccess = unchecked((uint)Marshal.ReadInt32(grantedBuffer));
            error = unchecked((uint)Marshal.ReadInt32(errorBuffer));
            return error == 0 && (grantedAccess & desiredAccess) == desiredAccess;
        }
        finally
        {
            Marshal.FreeHGlobal(grantedBuffer);
            Marshal.FreeHGlobal(errorBuffer);
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct AuthzAccessRequest
    {
        public uint DesiredAccess;
        public IntPtr PrincipalSelfSid;
        public IntPtr ObjectTypeList;
        public uint ObjectTypeListLength;
        public IntPtr OptionalArguments;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct AuthzAccessReply
    {
        public uint ResultListLength;
        public IntPtr GrantedAccessMask;
        public IntPtr SaclEvaluationResults;
        public IntPtr Error;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Luid
    {
        public uint LowPart;
        public int HighPart;
    }
}

