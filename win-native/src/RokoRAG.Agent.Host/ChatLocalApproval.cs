// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.IO.Pipes;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;

namespace RokoRAG.Agent.Host;

/// <summary>Durable MCP consent with a locally held token for single-user document authorization.</summary>
[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class ChatLocalApproval(string? ownerSid, string? ownerFile = null,
    string pipeName = ChatLocalApproval.PipeName, string? grantFile = null, string? grantKey = null,
    bool perConnection = false) : BackgroundService
{
    private string? approvedOwner = ownerSid;
    public const string PipeName = "RokoRAG.Agent.ChatApproval.v1";
    private readonly object gate = new();
    private readonly Dictionary<string, Pending> pending = new(StringComparer.Ordinal);
    private readonly Dictionary<string, WindowsIdentity> sessions = new(StringComparer.Ordinal);
    private sealed record Pending(string Digest, DateTimeOffset Expires, string? Subject, string? ClientId, string Name);
    private sealed record Grant(string Key, string Subject, string Owner);
    private Grant? durableGrant = perConnection ? null : LoadGrant(grantFile, grantKey, ownerSid);
    private readonly DirectConnectionGrants? connections = perConnection
        ? new DirectConnectionGrants(grantFile! + ".connections", grantKey!, ownerSid) : null;
    public bool LegacyDirectApproval => perConnection && File.Exists(grantFile);

    public string Begin(string digest, string? clientId = null, string name = "Direct MCP connection")
    {
        lock (gate)
        {
            foreach (var entry in pending.Where(p => p.Value.Expires <= DateTimeOffset.UtcNow).ToArray())
                pending.Remove(entry.Key);
            if (pending.Count >= 32) throw new InvalidOperationException("Too many pending approvals.");
            string code = Convert.ToHexString(RandomNumberGenerator.GetBytes(16));
            if (perConnection && string.IsNullOrEmpty(clientId)) throw new InvalidOperationException("Missing client.");
            // A prior grant allows token renewal, not a new authorization exchange.
            // The paired application must verify approval authority for each request.
            pending.Add(code, new(digest, DateTimeOffset.UtcNow.AddMinutes(5), null, clientId, name));
            return code;
        }
    }

    public string? Consume(string code, string digest)
    {
        lock (gate)
        {
            if (!pending.TryGetValue(code, out var value) || value.Expires <= DateTimeOffset.UtcNow ||
                value.Digest != digest || value.Subject is null) return null;
            pending.Remove(code);
            return sessions.ContainsKey(value.Subject) ? value.Subject : null;
        }
    }

    public bool IsActive(string? subject, string? clientId = null)
    {
        lock (gate) return subject is not null && sessions.ContainsKey(subject) &&
            (connections is null || connections.Matches(subject, clientId));
    }

    public string? UserSid(string? subject)
    {
        lock (gate)
        {
            return subject is not null && sessions.TryGetValue(subject, out WindowsIdentity? identity)
                ? identity.User?.Value : null;
        }
    }

    // Console consent is authenticated by the paired controller. Native normally
    // runs as a service; its configured account supplies the single-user token.
    // Owner binding still prevents switching an existing grant to another account.
    public bool ApproveFromConsole(string code)
    {
        using var caller = WindowsIdentity.GetCurrent();
        if (caller.User is null || caller.IsSystem)
            return false;
        lock (gate)
        {
            if (!OwnerMatches(caller.User.Value)) return false;
            if (code.Length != 32 || !code.All(Uri.IsHexDigit) || sessions.Count >= 16 ||
                !pending.TryGetValue(code, out var request) || request.Subject is not null ||
                request.Expires <= DateTimeOffset.UtcNow) return false;
            if (!BindOwner(caller.User.Value)) return false;
            ApproveRequest(code, request, caller);
            return true;
        }
    }

    private static readonly object OwnerGate = new();
    public string? ApproveBrowserOwner()
    {
        using var caller = WindowsIdentity.GetCurrent();
        if (caller.User is null || caller.IsSystem) return null;
        lock (gate) return OwnerMatches(caller.User.Value) && BindOwner(caller.User.Value) ? caller.User.Value : null;
    }

    private void ApproveRequest(string code, Pending request, WindowsIdentity caller)
    {
        string subject = connections?.ForClient(request.ClientId!)?.Id ?? durableGrant?.Subject ?? Guid.NewGuid().ToString("N");
        if (connections is not null)
        {
            if (connections.ForClient(request.ClientId!) is null)
                connections.Add(subject, request.ClientId!, request.Name, caller.User!.Value);
        }
        else
        {
            var grant = new Grant(grantKey!, subject, caller.User!.Value);
            PersistGrant(grant);
            durableGrant = grant;
        }
        if (!sessions.ContainsKey(subject)) sessions.Add(subject, new WindowsIdentity(caller.Token));
        pending[code] = request with { Subject = subject };
    }

    public DirectConnectionGrants.Grant[] Connections()
    {
        lock (gate) return connections?.List() ?? [];
    }

    public bool RenameConnection(string id, string name)
    {
        lock (gate) return connections?.Rename(id, name) == true;
    }

    public bool RevokeConnection(string id)
    {
        lock (gate)
        {
            if (connections?.Revoke(id) != true) return false;
            if (sessions.Remove(id, out var identity)) identity.Dispose();
            foreach (var entry in pending.Where(p => p.Value.Subject == id).ToArray()) pending.Remove(entry.Key);
            return true;
        }
    }

    private bool OwnerMatches(string sid)
    {
        if (ownerFile is not null && File.Exists(ownerFile)) approvedOwner = File.ReadAllText(ownerFile).Trim();
        return approvedOwner is null || approvedOwner == sid;
    }

    private bool BindOwner(string sid)
    {
        lock (OwnerGate)
        {
            if (!OwnerMatches(sid)) return false;
            if (approvedOwner == sid) return true;
            if (ownerFile is null) return false;
            if (approvedOwner is null)
            {
                using var output = new FileStream(ownerFile, FileMode.CreateNew, FileAccess.Write, FileShare.None);
                output.Write(Encoding.UTF8.GetBytes(sid));
                output.Flush(true);
                approvedOwner = sid;
            }
            return true;
        }
    }

    public T AsUser<T>(string subject, Func<T> operation)
    {
        // Hold the lock through access checking so revocation cannot close a token mid-use.
        lock (gate)
        {
            if (!sessions.TryGetValue(subject, out WindowsIdentity? identity))
                throw new UnauthorizedAccessException();
            return WindowsIdentity.RunImpersonated(identity.AccessToken, operation);
        }
    }

    public override Task StartAsync(CancellationToken cancellationToken)
    {
        // Restore consent before the HTTP listener can report ready. BackgroundService
        // ExecuteAsync runs asynchronously and otherwise races the first token request.
        using var runtime = WindowsIdentity.GetCurrent();
        lock (gate) Restore(runtime);
        return base.StartAsync(cancellationToken);
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        PipeSecurity security = new();
        security.SetAccessRuleProtection(true, false);
        security.AddAccessRule(new(new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
            PipeAccessRights.FullControl, AccessControlType.Deny));
        security.AddAccessRule(new(new SecurityIdentifier(WellKnownSidType.InteractiveSid, null), PipeAccessRights.ReadWrite, AccessControlType.Allow));
        using var runtime = WindowsIdentity.GetCurrent();
        security.AddAccessRule(new(runtime.User!, PipeAccessRights.FullControl, AccessControlType.Allow));
        NamedPipeServerStream Create(bool first) => NamedPipeServerStreamAcl.Create(pipeName,
            PipeDirection.InOut, 2, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous | (first ? PipeOptions.FirstPipeInstance : PipeOptions.None), 0, 4096, security);
        using var cleanup = stoppingToken.Register(() => { lock (gate) ClearSessions(); });
        NamedPipeServerStream pipe = Create(true);
        try
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                await pipe.WaitForConnectionAsync(stoppingToken);
                using var connection = pipe;
                pipe = Create(false);
                using var timeout = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
                timeout.CancelAfter(TimeSpan.FromSeconds(10));
                try
                {
                    byte[] buffer = new byte[129];
                    int length = 0;
                    while (length < buffer.Length)
                    {
                        int count = await connection.ReadAsync(buffer.AsMemory(length), timeout.Token);
                        if (count == 0) break;
                        length += count;
                        if (buffer[length - 1] == '\n') break;
                    }
                    string code = Encoding.ASCII.GetString(buffer, 0, length).Trim();
                    bool approved = false;
                    connection.RunAsClient(() =>
                    {
                        using WindowsIdentity? caller = WindowsIdentity.GetCurrent(true);
                        if (caller?.User is null || caller.IsSystem ||
                            !new WindowsPrincipal(caller).IsInRole(new SecurityIdentifier(WellKnownSidType.InteractiveSid, null))) return;
                        lock (gate)
                        {
                            if (!OwnerMatches(caller.User.Value)) return;
                            if (code == "REVOKE") { Revoke(); approved = true; return; }
                            if (sessions.Count >= 16 || !pending.TryGetValue(code, out var request) || request.Subject is not null ||
                                request.Expires <= DateTimeOffset.UtcNow) return;
                            // First explicit local consent chooses the single user; deployment cannot choose a SID.
                            bool bound = WindowsIdentity.RunImpersonated(Microsoft.Win32.SafeHandles.SafeAccessTokenHandle.InvalidHandle,
                                () => BindOwner(caller.User.Value));
                            if (!bound) return;
                            // Duplicate the caller's actual token. No SID assertion or service-account fallback.
                            ApproveRequest(code, request, caller);
                            approved = true;
                        }
                    });
                    await connection.WriteAsync(Encoding.ASCII.GetBytes(approved ? "OK\n" : "DENIED\n"), timeout.Token);
                }
                catch (Exception error) when (error is IOException or OperationCanceledException or UnauthorizedAccessException) { }
            }
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested) { }
        finally { pipe.Dispose(); lock (gate) ClearSessions(); }
    }

    public void Revoke()
    {
        lock (gate)
        {
            ClearSessions();
            durableGrant = null;
            connections?.Clear();
            if (grantFile is not null)
            {
                try { File.Delete(grantFile); }
                catch (FileNotFoundException) { }
            }
        }
    }

    private void ClearSessions()
    {
        foreach (var identity in sessions.Values) identity.Dispose();
        sessions.Clear(); pending.Clear();
    }

    private void Restore(WindowsIdentity identity)
    {
        if (connections is not null && identity.User is not null && !identity.IsSystem && identity.User.Value == approvedOwner)
            foreach (var grant in connections.List()) sessions[grant.Id] = new WindowsIdentity(identity.Token);
        if (durableGrant is null || identity.User is null || identity.IsSystem ||
            identity.User.Value != approvedOwner) return;
        sessions[durableGrant.Subject] = new WindowsIdentity(identity.Token);
    }

    private static Grant? LoadGrant(string? path, string? expectedKey, string? expectedOwner)
    {
        if (path is null || expectedKey is null || expectedOwner is null || !File.Exists(path)) return null;
        try
        {
            string[] values = File.ReadAllLines(path, Encoding.UTF8);
            return values.Length == 3 && values[0] == expectedKey && values[2] == expectedOwner &&
                Guid.TryParseExact(values[1], "N", out _) ? new(values[0], values[1], values[2]) : null;
        }
        catch (IOException) { return null; }
        catch (UnauthorizedAccessException) { return null; }
    }

    private void PersistGrant(Grant grant)
    {
        if (grantFile is null || grantKey is null) throw new InvalidOperationException("Durable chat grant storage is unavailable.");
        string temporary = grantFile + ".tmp-" + Guid.NewGuid().ToString("N");
        try
        {
            using (var output = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                output.Write(Encoding.UTF8.GetBytes(grant.Key + "\n" + grant.Subject + "\n" + grant.Owner));
                output.Flush(true);
            }
            File.Move(temporary, grantFile, true);
        }
        finally
        {
            try { File.Delete(temporary); }
            catch (FileNotFoundException) { }
        }
    }

    public static async Task<int> SendAsync(string code, string provider = "openai")
    {
        code = code.Trim();
        if (provider is not ("openai" or "claude" or "direct")) return 2;
        if (code != "REVOKE" && (code.Length != 32 || !code.All(Uri.IsHexDigit))) return 2;
        Console.WriteLine(code == "REVOKE" ? $"Revoke RokoRAG {provider} connections? Type REVOKE:" :
            $"Approve the RokoRAG {provider} request you initiated, using this Windows account? Type APPROVE:");
        if (Console.ReadLine() != (code == "REVOKE" ? "REVOKE" : "APPROVE")) return 1;
        using var pipe = new NamedPipeClientStream(".", PipeName + (provider == "openai" ? "" : "." + provider), PipeDirection.InOut,
            PipeOptions.Asynchronous, TokenImpersonationLevel.Impersonation);
        await pipe.ConnectAsync(5000);
        await pipe.WriteAsync(Encoding.ASCII.GetBytes(code + "\n"));
        byte[] result = new byte[32];
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        int count = await pipe.ReadAsync(result, timeout.Token);
        bool ok = Encoding.ASCII.GetString(result, 0, count) == "OK\n";
        Console.WriteLine(ok ? "Completed. Return to your RokoRAG client." : "Approval denied or expired.");
        return ok ? 0 : 3;
    }
}
