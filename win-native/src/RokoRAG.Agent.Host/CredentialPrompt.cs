// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.ComponentModel;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Runtime.Versioning;
using RokoRAG.Agent.Management;

namespace RokoRAG.Agent.Host;

[SupportedOSPlatform("windows")]
internal static class CredentialPrompt
{
    public static async Task<int> RunAsync(string value, bool userCode = false)
    {
        Guid? requestId = null;
        string? code = null;
        if (userCode)
        {
            code = value.Trim().ToUpperInvariant();
            if (code.Length != 8 || code.Any(character => !Uri.IsHexDigit(character))) return 2;
        }
        else
        {
            if (!Uri.TryCreate(value, UriKind.Absolute, out Uri? uri) || uri.Scheme != "rokorag-native" ||
                uri.AbsolutePath != "credentials" || !uri.Query.StartsWith("?request=", StringComparison.Ordinal) ||
                !Guid.TryParse(uri.Query[9..], out Guid parsed)) return 2;
            requestId = parsed;
        }
        uint package = 0; IntPtr output = IntPtr.Zero; bool save = false;
        CredUiInfo info = new() { Size = Marshal.SizeOf<CredUiInfo>(), CaptionText = "RokoRAG Native Agent",
            MessageText = "Enter the Windows credentials used to access this watched root." };
        uint result = CredUIPromptForWindowsCredentialsW(ref info, 0, ref package, IntPtr.Zero, 0,
            out output, out uint size, ref save, 0x1);
        if (result == 1223) return 1;
        if (result != 0) throw new Win32Exception((int)result);
        StringBuilder username = new(513), domain = new(256), password = new(513);
        try
        {
            int usernameSize = username.Capacity, domainSize = domain.Capacity, passwordSize = password.Capacity;
            if (!CredUnPackAuthenticationBufferW(0, output, size, username, ref usernameSize,
                domain, ref domainSize, password, ref passwordSize)) throw new Win32Exception();
            string account = domain.Length > 0 ? domain + "\\" + username : username.ToString();
            byte[] payload = JsonSerializer.SerializeToUtf8Bytes(new { RequestId = requestId, UserCode = code,
                Username = account, Password = password.ToString() });
            try
            {
                using NamedPipeClientStream pipe = new(".", CredentialAuthorizationService.PipeName, PipeDirection.InOut,
                    PipeOptions.Asynchronous);
                await pipe.ConnectAsync(5000);
                await pipe.WriteAsync(payload); await pipe.WriteAsync("\n"u8.ToArray()); await pipe.FlushAsync();
                byte[] response = new byte[64];
                int count = await pipe.ReadAsync(response);
                return Encoding.UTF8.GetString(response, 0, count).Contains("true", StringComparison.Ordinal) ? 0 : 3;
            }
            finally { CryptographicOperations.ZeroMemory(payload); }
        }
        finally
        {
            password.Length = password.Capacity;
            for (int i = 0; i < password.Capacity; i++) password[i] = '\0';
            CoTaskMemFree(output);
        }
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct CredUiInfo { public int Size; public IntPtr Parent; public string MessageText; public string CaptionText; public IntPtr Banner; }
    [DllImport("credui.dll", CharSet = CharSet.Unicode)] private static extern uint CredUIPromptForWindowsCredentialsW(ref CredUiInfo info, uint error, ref uint package, IntPtr input, uint inputSize, out IntPtr output, out uint outputSize, ref bool save, uint flags);
    [DllImport("credui.dll", CharSet = CharSet.Unicode, SetLastError = true)] private static extern bool CredUnPackAuthenticationBufferW(uint flags, IntPtr buffer, uint size, StringBuilder user, ref int userSize, StringBuilder domain, ref int domainSize, StringBuilder password, ref int passwordSize);
    [DllImport("ole32.dll")] private static extern void CoTaskMemFree(IntPtr value);
}
