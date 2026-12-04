// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.IO.Pipes;
using System.Runtime.Versioning;
using System.Security;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text.Json;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Management;

[SupportedOSPlatform("windows")]
public sealed class RegistrationAdminService(NativeTrustAuthority registrations,
    ILogger<RegistrationAdminService> logger, Func<object>? listEncryptionKeys = null, Func<object>? removeInstallationSecrets = null) : BackgroundService
{
    private readonly SecurityIdentifier runtimeSid = WindowsIdentity.GetCurrent().User
        ?? throw new InvalidOperationException("Missing Agent runtime SID.");
    public static string PipeName(int processId) => $"RokoRAG.Agent.Registration.{processId}";
    public sealed record AdminRequest(string Operation, string? AgentEndpoint = null, Guid? ControllerId = null, string? Issuer = null, string? Serial = null);

    public static PipeSecurity CreateSecurity()
    {
        PipeSecurity security = new();
        security.SetAccessRuleProtection(true, false);
        security.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
            PipeAccessRights.FullControl, AccessControlType.Deny));
        using WindowsIdentity runtime = WindowsIdentity.GetCurrent();
        foreach (SecurityIdentifier sid in new[] { runtime.User!,
            new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null),
            new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null) }.Distinct())
            security.AddAccessRule(new PipeAccessRule(sid, PipeAccessRights.FullControl, AccessControlType.Allow));
        return security;
    }

    public static bool IsAuthorized(WindowsIdentity? identity, SecurityIdentifier runtimeSid) =>
        identity is not null && identity.ImpersonationLevel >= TokenImpersonationLevel.Identification &&
        ((identity.User is { } callerSid && runtimeSid.Equals(callerSid)) || identity.IsSystem ||
         new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator));

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        NamedPipeServerStream CreatePipe(bool first) => NamedPipeServerStreamAcl.Create(
            PipeName(Environment.ProcessId), PipeDirection.InOut, 2, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous | (first ? PipeOptions.FirstPipeInstance : PipeOptions.None),
            16384, 16384, CreateSecurity());
        NamedPipeServerStream pipe = CreatePipe(true);
        try
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                try { await pipe.WaitForConnectionAsync(stoppingToken); }
                catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested) { break; }
                using NamedPipeServerStream connection = pipe;
                pipe = CreatePipe(false);
                using CancellationTokenSource timeout = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
                timeout.CancelAfter(TimeSpan.FromSeconds(30));
                try
                {
                    byte[] input = new byte[16385];
                    int count = 0;
                    while (count < input.Length)
                    {
                        int read = await connection.ReadAsync(input.AsMemory(count), timeout.Token);
                        if (read == 0) break;
                        count += read;
                        if (input[count - 1] == (byte)'\n') break;
                    }
                    // Impersonate only to inspect the client's token, after reading its request.
                    // Mutations run back under the Agent account, never under caller impersonation.
                    bool authorized = false;
                    bool administrator = false;
                    string? actor = null;
                    connection.RunAsClient(() =>
                    {
                        using WindowsIdentity? identity = WindowsIdentity.GetCurrent(ifImpersonating: true);
                        authorized = IsAuthorized(identity, runtimeSid);
                        administrator = identity is not null && (identity.IsSystem || new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator));
                        actor = identity?.User?.Value;
                    });
                    object response;
                    using var auditActor = registrations.Audit.As(new AuditActor("windows-sid", actor));
                    if (!authorized)
                    {
                        registrations.Audit.Denied(AuditAction.AuthorizationDenied);
                        response = new { ok = false, error = "ADMINISTRATOR_REQUIRED" };
                    }
                    else
                    {
                        try
                        {
                            if (count > 16384) throw new JsonException();
                            AdminRequest request = JsonSerializer.Deserialize<AdminRequest>(input.AsSpan(0, count), NativeTrustAuthority.Json)
                                ?? throw new JsonException();
                            if (!administrator)
                            {
                                registrations.Audit.Denied(AuditAction.AuthorizationDenied);
                                throw new RegistrationException(403, "ADMINISTRATOR_REQUIRED");
                            }
                            object result = Dispatch(request);
                            response = new { ok = true, result, audit_warning = registrations.Audit.Available ? null : "Windows audit recording unavailable; revocation remains permitted." };
                            logger.LogInformation("Registration operation {Operation} completed for authorized local account {Sid}.", request.Operation, actor);
                        }
                        catch (JsonException) { response = new { ok = false, error = "INVALID_REQUEST" }; }
                        catch (Exception error) when (error is ArgumentException or FormatException or KeyNotFoundException)
                        { response = new { ok = false, error = "INVALID_REQUEST" }; }
                        catch (RegistrationException error) { response = new { ok = false, error = error.Code }; }
                        catch (AuditUnavailableException error) { response = new { ok = false, error = error.Message }; }
                        catch (Exception error) when (error is IOException or UnauthorizedAccessException or System.ComponentModel.Win32Exception)
                        { response = new { ok = false, error = "REGISTRATION_STORAGE_UNAVAILABLE" }; }
                    }
                    byte[] output = JsonSerializer.SerializeToUtf8Bytes(response, NativeTrustAuthority.Json);
                    try
                    {
                        await connection.WriteAsync(output, timeout.Token);
                        await connection.WriteAsync("\n"u8.ToArray(), timeout.Token);
                        await connection.FlushAsync(timeout.Token);
                    }
                    finally { System.Security.Cryptography.CryptographicOperations.ZeroMemory(output); }
                }
                catch (Exception error) when (error is IOException or OperationCanceledException or UnauthorizedAccessException or SecurityException)
                { logger.LogDebug("Registration administration connection ended without a completed response."); }
            }
        }
        finally { pipe.Dispose(); }
    }

    private object Dispatch(AdminRequest request)
    {
        if (request.Operation == "audit-status") return registrations.Audit.Status();
        if (request.Operation == "status") return registrations.Status();
        // Fixed vocabulary only: never place arbitrary command text in the audit log.
        if (request.Operation is not ("remove-installation-secrets" or "list-encryption-keys" or "create-pairing-code" or
            "deregister-application" or "revoke-certificate" or "retire-issuer"))
            throw new RegistrationException(400, "INVALID_REQUEST");
        bool revocation = request.Operation is "deregister-application" or "revoke-certificate" or "retire-issuer";
        using var operation = registrations.Audit.Begin(AuditAction.LocalAdministration, request.Operation,
            mutation: request.Operation != "list-encryption-keys", revocation: revocation);
        object result = DispatchOperation(request);
        operation.Complete();
        return result;
    }

    private object DispatchOperation(AdminRequest request)
    {
        switch (request.Operation)
        {
            case "remove-installation-secrets":
                return removeInstallationSecrets?.Invoke() ?? throw new RegistrationException(409, "CLEANUP_UNAVAILABLE");
            case "list-encryption-keys":
                return new { keys = listEncryptionKeys?.Invoke() ?? throw new InvalidOperationException("Key listing is unavailable.") };
            case "create-pairing-code" when request.AgentEndpoint is not null:
                return new { code = registrations.CreateCode(request.AgentEndpoint, request.ControllerId) };
            case "deregister-application" when request.ControllerId is { } controller:
                registrations.Revoke(controller);
                return new { revoked = true };
            case "revoke-certificate" when request.Issuer is { } certificateIssuer && request.Serial is { } serial:
                registrations.RevokeCertificate(certificateIssuer, serial);
                return new { revoked = true };
            case "retire-issuer" when request.Issuer is { } issuer:
                registrations.RetireIssuer(issuer);
                return new { retired = true };
            case "status": return registrations.Status();
            default: throw new RegistrationException(400, "INVALID_REQUEST");
        }
    }
}
