// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Diagnostics;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text.Json;
using Microsoft.Win32.SafeHandles;
using RokoRAG.Agent.Management;

namespace RokoRAG.Agent.Host;

/// <summary>Exports initial enrollment from the running local Agent without the Docker application.</summary>
[SupportedOSPlatform("windows")]
public static class RegistrationExport
{
    private sealed record Options(string? AgentEndpoint, string? Replacement, string Operation, string? Issuer, string? Serial);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe, out uint processId);

    public static async Task<int> RunAsync(string[] arguments)
    {
        if (!OperatingSystem.IsWindows())
        {
            Console.Error.WriteLine("Registration export requires Windows.");
            return 1;
        }
        try
        {
            Options options = Parse(arguments);
            using WindowsIdentity identity = WindowsIdentity.GetCurrent();
            if (!new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator))
                throw new InvalidOperationException("Run the export from an elevated local administrator terminal.");

            string endpoint = options.AgentEndpoint ?? (options.Operation == "create-pairing-code"
                ? $"https://{System.Net.Dns.GetHostEntry(System.Net.Dns.GetHostName()).HostName}:7446" : "https://localhost:7446");
            if (!Uri.TryCreate(endpoint, UriKind.Absolute, out Uri? uri) || uri.Scheme != Uri.UriSchemeHttps ||
                string.IsNullOrEmpty(uri.Host) || !string.IsNullOrEmpty(uri.UserInfo) ||
                uri.AbsolutePath != "/" || !string.IsNullOrEmpty(uri.Query) || !string.IsNullOrEmpty(uri.Fragment))
                throw new ArgumentException("Use a Native Agent pairing URL such as https://native.example.com:7446.");

            if (options.Operation == "create-pairing-code")
                Console.WriteLine("Pairing code valid for 30 minutes. Paste into Linux setup; do not share or log it.");
            using Process agent = FindRunningAgent();
            string code = await SendAsync(agent, new(options.Operation, options.Operation == "create-pairing-code" ? endpoint : null,
                options.Replacement is null ? null : Guid.Parse(options.Replacement), options.Issuer, options.Serial));
            Console.WriteLine(code);
            return 0;
        }
        catch (Exception error) when (error is ArgumentException or InvalidOperationException or IOException or
                                      UnauthorizedAccessException or System.ComponentModel.Win32Exception or JsonException or
                                      OperationCanceledException or System.Net.Sockets.SocketException)
        {
            Console.Error.WriteLine($"Registration export failed: {error.Message}");
            return 1;
        }
    }

    private static Options Parse(string[] arguments)
    {
        string operation = "create-pairing-code";
        string? endpoint = null;
        string? output = null;
        string? issuer = null, serial = null;
        for (int index = 0; index < arguments.Length; index++)
        {
            switch (arguments[index])
            {
                case "--remove-installation-secrets":
                    operation = "remove-installation-secrets"; break;
                case "--trust-status":
                    operation = "status"; break;
                case "--audit-status":
                    operation = "audit-status"; break;
                case "--list-encryption-keys":
                    operation = "list-encryption-keys"; break;
                case "--revoke-controller" when index + 1 < arguments.Length:
                    operation = "deregister-application"; output = arguments[++index]; break;
                case "--revoke-certificate" when index + 2 < arguments.Length:
                    operation = "revoke-certificate"; issuer = arguments[++index]; serial = arguments[++index]; break;
                case "--retire-issuer" when index + 1 < arguments.Length:
                    operation = "retire-issuer"; issuer = arguments[++index]; break;
                case "--create-pairing-code":
                    break;
                case "--agent-endpoint" when index + 1 < arguments.Length && endpoint is null:
                    endpoint = arguments[++index];
                    break;
                case "--replace-controller" when index + 1 < arguments.Length && output is null:
                    output = arguments[++index];
                    break;
                default:
                    throw new ArgumentException("Use --create-pairing-code [--agent-endpoint URL] [--replace-controller ID], --trust-status, --audit-status, --list-encryption-keys, --revoke-controller ID, --revoke-certificate ISSUER SERIAL, or --retire-issuer ISSUER.");
            }
        }
        return new(endpoint, output, operation, issuer, serial);
    }

    private static Process FindRunningAgent()
    {
        string executable = Environment.ProcessPath ?? throw new InvalidOperationException("Cannot identify the Native executable.");
        List<Process> matches = [];
        foreach (Process process in Process.GetProcessesByName(Path.GetFileNameWithoutExtension(executable)))
        {
            try
            {
                if (process.Id != Environment.ProcessId && !process.HasExited &&
                    string.Equals(Path.GetFullPath(process.MainModule?.FileName ?? ""),
                                  Path.GetFullPath(executable), StringComparison.OrdinalIgnoreCase))
                    matches.Add(process);
                else process.Dispose();
            }
            catch
            {
                process.Dispose();
            }
        }
        if (matches.Count == 1) return matches[0];
        foreach (Process match in matches) match.Dispose();
        throw new InvalidOperationException(matches.Count == 0
            ? "No running Agent using this executable was found. Start the installed Agent and run its executable with --create-pairing-code."
            : "More than one Agent uses this executable. Stop extra instances before exporting registration.");
    }

    private static async Task<string> SendAsync(Process agent, RegistrationAdminService.AdminRequest request)
    {
        using NamedPipeClientStream pipe = new(".", RegistrationAdminService.PipeName(agent.Id),
            PipeDirection.InOut, PipeOptions.Asynchronous, TokenImpersonationLevel.Identification);
        using CancellationTokenSource timeout = new(TimeSpan.FromSeconds(35));
        await pipe.ConnectAsync(timeout.Token);
        if (!GetNamedPipeServerProcessId(pipe.SafePipeHandle, out uint serverProcessId) ||
            serverProcessId != agent.Id || agent.HasExited)
            throw new InvalidOperationException("The registration pipe does not belong to the selected running Agent.");
        byte[] command = JsonSerializer.SerializeToUtf8Bytes(request, NativeTrustAuthority.Json);
        try
        {
            await pipe.WriteAsync(command, timeout.Token);
            await pipe.WriteAsync("\n"u8.ToArray(), timeout.Token);
            await pipe.FlushAsync(timeout.Token);
        }
        finally { CryptographicOperations.ZeroMemory(command); }

        byte[] response = new byte[1024 * 1024 + 1];
        int count = 0;
        while (count < response.Length)
        {
            int read = await pipe.ReadAsync(response.AsMemory(count, 1), timeout.Token);
            if (read == 0) break;
            count += read;
            if (response[count - 1] == (byte)'\n') break;
        }
        if (count == 0 || count > 1024 * 1024 || response[count - 1] != (byte)'\n' || agent.HasExited)
            throw new InvalidOperationException("The Agent returned an invalid registration response.");
        try
        {
            using JsonDocument document = JsonDocument.Parse(response.AsMemory(0, count));
            JsonElement root = document.RootElement;
            if (!root.TryGetProperty("ok", out JsonElement ok) || ok.ValueKind != JsonValueKind.True)
            {
                string code = root.TryGetProperty("error", out JsonElement error) ? error.GetString() ?? "UNKNOWN" : "UNKNOWN";
                throw new InvalidOperationException($"The Agent rejected registration export ({code}).");
            }
            if (root.TryGetProperty("audit_warning", out var warning) && warning.ValueKind == JsonValueKind.String)
                Console.Error.WriteLine(warning.GetString());
            return root.GetProperty("result").TryGetProperty("code", out var pairingCode) ? pairingCode.GetString()! : root.GetProperty("result").GetRawText();
        }
        finally { CryptographicOperations.ZeroMemory(response); }
    }

}
