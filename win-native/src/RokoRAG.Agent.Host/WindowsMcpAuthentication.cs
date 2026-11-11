// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
using System.Net;
using System.Net.Security;
using System.Runtime.InteropServices;
using System.Security.Authentication.ExtendedProtection;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.FileAuthz;

namespace RokoRAG.Agent.Host;

/// <summary>Windows credential exchange carried by MCP's HTTPS API and the paired
/// application channel. No listener, certificate, password or SID claim is supplied
/// by the desktop. SSPI signing binds issuance to this resource and a fresh exchange.
/// This is application binding, not a claim of end-to-end TLS channel binding.</summary>
[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class WindowsMcpAuthentication : IDisposable
{
    public sealed record Request(string Resource, string Session = "", string Blob = "", string Proof = "");
    public sealed record Reply(int Status, object Body);
    private readonly string resource;
    // Windows supplies the receiver name, independently of the public MCP host.
    private readonly string target = "HTTP/" + Environment.MachineName;
    private readonly Func<bool> active;
    private readonly object gate = new();
    private readonly Dictionary<string, Exchange> exchanges = new(StringComparer.Ordinal);
    private readonly TimeProvider clock;
    private readonly Timer cleanup;
    private DateTimeOffset window;
    private int starts;
    private bool disposed;
    public WindowsDesktopSessions Sessions { get; } = new();
    private readonly WindowsFileAuthorizationService authorization = new(NullLogger<WindowsFileAuthorizationService>.Instance);

    public WindowsMcpAuthentication(string resource, Func<bool> active, TimeProvider? clock = null)
    {
        if (!Uri.TryCreate(resource, UriKind.Absolute, out var uri) || uri.Scheme != "https" ||
            uri.AbsolutePath != "/mcp" || uri.UserInfo.Length != 0 || uri.Query.Length != 0 || uri.Fragment.Length != 0)
            throw new ArgumentException("A canonical HTTPS MCP resource is required.");
        this.resource = resource;
        this.active = active;
        this.clock = clock ?? TimeProvider.System;
        window = this.clock.GetUtcNow();
        cleanup = new Timer(_ => { lock (gate) Prune(); }, null, TimeSpan.FromSeconds(5), TimeSpan.FromSeconds(5));
    }

    private void Prune()
    {
        foreach (var item in exchanges.Where(p => p.Value.Expires <= clock.GetUtcNow()).ToArray())
        { exchanges.Remove(item.Key); item.Value.Dispose(); }
    }

    public Reply Process(string? json)
    {
        if (json is null || json.Length > 32768) return Error(400);
        Request? request;
        try { request = JsonSerializer.Deserialize<Request>(json, new JsonSerializerOptions(JsonSerializerDefaults.Web)); }
        catch (JsonException) { return Error(400); }
        if (request is null || request.Resource != resource || request.Session is null || request.Blob is null || request.Proof is null ||
            request.Session.Length > 64 || request.Blob.Length > 24000 || request.Proof.Length > 4096) return Error(400);
        lock (gate)
        {
            if (disposed || !active()) return Error(403);
            Prune();
            if (request.Session.Length == 0)
            {
                if (request.Blob.Length != 0 || request.Proof.Length != 0) return Error(400);
                if (clock.GetUtcNow() - window >= TimeSpan.FromMinutes(1)) { window = clock.GetUtcNow(); starts = 0; }
                if (++starts > 240 || exchanges.Count >= 64) return Error(429);
                string id = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
                exchanges.Add(id, new Exchange(resource, target, clock.GetUtcNow().AddSeconds(30)));
                return new(200, new { step = "continue", session = id, blob = "", protocol = 3, target,
                    verifiedWindowsIdentity = true });
            }
            if (!exchanges.TryGetValue(request.Session, out var state)) return Error(403);
            bool retain = false;
            try
            {
                if (++state.Rounds > 6) return Error(403);
                if (state.Completed)
                {
                    if (request.Blob.Length != 0 || request.Proof.Length == 0) return Error(403);
                    byte[] message = Encoding.UTF8.GetBytes("RokoRAG Windows MCP v3\n" + resource + "\n" + request.Session + "\n" + state.Nonce + "\n" + target);
                    if (!state.Authentication.VerifyIntegrityCheck(message, Convert.FromBase64String(request.Proof)) ||
                        !active() || state.Authentication.RemoteIdentity is not WindowsIdentity identity) return Error(403);
                    return new(200, new { access_token = Sessions.Issue(identity), token_type = "Bearer",
                        expires_in = WindowsDesktopSessions.LifetimeSeconds });
                }
                if (request.Blob.Length == 0 || request.Proof.Length != 0) return Error(400);
                string? outgoing = state.Authentication.GetOutgoingBlob(request.Blob, out var status);
                if (status is not (NegotiateAuthenticationStatusCode.Completed or NegotiateAuthenticationStatusCode.ContinueNeeded))
                    return Error(403);
                state.Completed = status == NegotiateAuthenticationStatusCode.Completed;
                retain = true;
                return new(200, new { step = state.Completed ? "proof" : "continue", session = request.Session,
                    blob = outgoing ?? "", nonce = state.Completed ? state.Nonce : "" });
            }
            catch (Exception error) when (error is FormatException or System.ComponentModel.Win32Exception or
                UnauthorizedAccessException or System.Security.Authentication.AuthenticationException)
            { return Error(403); }
            catch (InvalidOperationException) { return Error(429); }
            finally
            {
                if (!retain) { exchanges.Remove(request.Session); state.Dispose(); }
            }
        }
    }

    private static Reply Error(int status) => new(status, new { error = status == 429 ? "temporarily_unavailable" : "windows_authentication_failed" });
    public string? ResolveSid(string token)
    {
        if (!active()) return null;
        using var identity = Sessions.Acquire(token);
        return identity?.User?.Value;
    }
    public async Task<IReadOnlyList<FileAuthorizationDecision>> AuthorizeAsync(string token,
        IReadOnlyList<FileAuthorizationRequest> files, CancellationToken ct)
    {
        if (!active()) throw new UnauthorizedAccessException();
        using var identity = Sessions.Acquire(token) ?? throw new UnauthorizedAccessException();
        var result = await authorization.AuthorizeAsync(identity.AccessToken, files, ct);
        if (ResolveSid(token) != identity.User?.Value) throw new UnauthorizedAccessException();
        return result;
    }
    public void Revoke()
    {
        lock (gate)
        {
            foreach (var state in exchanges.Values) state.Dispose();
            exchanges.Clear();
            Sessions.Revoke();
        }
    }
    public void Dispose()
    {
        lock (gate) { disposed = true; Revoke(); Sessions.Dispose(); authorization.Dispose(); }
        cleanup.Dispose();
    }

    private sealed class Exchange : IDisposable
    {
        public DateTimeOffset Expires { get; }
        public int Rounds;
        public bool Completed;
        public string Nonce { get; } = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
        private readonly ResourceBinding binding;
        public NegotiateAuthentication Authentication { get; }
        public Exchange(string resource, string target, DateTimeOffset expires)
        {
            Expires = expires;
            binding = new(resource, target);
            Authentication = new(new NegotiateAuthenticationServerOptions {
                Package = "Negotiate", Credential = CredentialCache.DefaultNetworkCredentials,
                Binding = binding, Policy = new ExtendedProtectionPolicy(PolicyEnforcement.Always),
                RequiredProtectionLevel = ProtectionLevel.Sign,
                RequiredImpersonationLevel = TokenImpersonationLevel.Impersonation });
        }
        public void Dispose() { Authentication.Dispose(); binding.Dispose(); }
    }

    private sealed class ResourceBinding : ChannelBinding
    {
        public override int Size { get; }
        public ResourceBinding(string resource, string target)
        {
            byte[] data = Encoding.UTF8.GetBytes("RokoRAG Windows MCP v3\n" + resource + "\n" + target);
            byte[] buffer = new byte[32 + data.Length];
            System.Buffers.Binary.BinaryPrimitives.WriteInt32LittleEndian(buffer.AsSpan(24), data.Length);
            System.Buffers.Binary.BinaryPrimitives.WriteInt32LittleEndian(buffer.AsSpan(28), 32);
            data.CopyTo(buffer, 32);
            Size = buffer.Length;
            SetHandle(Marshal.AllocHGlobal(Size));
            Marshal.Copy(buffer, 0, handle, Size);
        }
        protected override bool ReleaseHandle() { Marshal.FreeHGlobal(handle); return true; }
    }
}
