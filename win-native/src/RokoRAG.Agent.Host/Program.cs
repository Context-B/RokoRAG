// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Net;
using System.Text.Json.Serialization;
using Microsoft.AspNetCore.Server.Kestrel.Core;
using Microsoft.AspNetCore.Server.Kestrel.Https;
using Microsoft.AspNetCore.RateLimiting;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.FileAuthz;
using RokoRAG.Agent.Host;
using RokoRAG.Agent.Management;
using RokoRAG.Agent.Storage;
using RokoRAG.Agent.Transport;
using RokoRAG.Agent.Audit;

bool initializeIdentityOnly = args.Contains("--initialize-identity", StringComparer.Ordinal);

if (args.Any(a => a is "--create-pairing-code" or "--trust-status" or "--audit-status" or "--remove-installation-secrets" or "--list-encryption-keys" or "--revoke-controller" or "--revoke-certificate" or "--retire-issuer"))
{
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException("Registration export requires Windows.");
    Environment.ExitCode = await RegistrationExport.RunAsync(args);
    return;
}
int chatApprovalArgument = Array.FindIndex(args, argument => argument == "--chat-approve");
if (chatApprovalArgument >= 0 || args.Contains("--chat-revoke", StringComparer.Ordinal))
{
    if (!OperatingSystem.IsWindows()) return;
    if (chatApprovalArgument >= 0 && chatApprovalArgument + 1 >= args.Length) { Environment.ExitCode = 2; return; }
    int providerArgument = Array.FindIndex(args, argument => argument == "--chat-provider");
    if (providerArgument >= 0 && providerArgument + 1 >= args.Length) { Environment.ExitCode = 2; return; }
    Environment.ExitCode = await ChatLocalApproval.SendAsync(chatApprovalArgument >= 0 ? args[chatApprovalArgument + 1] : "REVOKE",
        providerArgument >= 0 ? args[providerArgument + 1] : "openai");
    return;
}
int credentialArgument = Array.FindIndex(args, argument => argument == "--credential-authorization-uri");
int credentialCodeArgument = Array.FindIndex(args, argument => argument == "--credential-authorization-code");
if (credentialArgument >= 0 || credentialCodeArgument >= 0)
{
    int selected = credentialArgument >= 0 ? credentialArgument : credentialCodeArgument;
    if (!OperatingSystem.IsWindows() || selected + 1 >= args.Length) return;
    Environment.ExitCode = await CredentialPrompt.RunAsync(args[selected + 1], credentialCodeArgument >= 0);
    return;
}
WebApplicationBuilder builder = WebApplication.CreateBuilder(
    args.Where(argument => argument != "--initialize-identity" && argument != "--renew-certificate" && argument != "--reset-trust-identity").ToArray());
builder.Host.UseWindowsService(options => options.ServiceName = "RokoRAGNativeAgent");

AgentOptions agentOptions = builder.Configuration
    .GetSection("Agent")
    .Get<AgentOptions>() ?? new AgentOptions();

if (!OperatingSystem.IsWindows())
    throw new PlatformNotSupportedException("The Native Agent requires Windows for private identity protection.");
AgentCertificateStore certificateStore = new(agentOptions.DataDirectory);
using var auditSink = new WindowsAuditSink();
var audit = new AuditTrail(auditSink);
if (initializeIdentityOnly && builder.Configuration["runtime-sid"] is { } runtimeSid)
{
    using var caller = System.Security.Principal.WindowsIdentity.GetCurrent();
    using var auditActor = audit.As(new AuditActor("windows-sid", caller.User?.Value));
    try { NativeIdentityProvisioner.Run(certificateStore.IdentityDirectory, runtimeSid, audit); }
    catch (AuditUnavailableException error)
    {
        Console.Error.WriteLine(error.Message);
        Environment.ExitCode = 21;
    }
    catch (Exception error) when (error is UnauthorizedAccessException or IOException or System.Security.Cryptography.CryptographicException)
    {
        Console.Error.WriteLine($"Native identity provisioning could not complete: {error.Message}");
        Environment.ExitCode = 20;
    }
    return;
}
if (args.Contains("--reset-trust-identity", StringComparer.Ordinal))
{
    NativeIdentityReset.Run(certificateStore.IdentityDirectory, audit);
    return;
}
using var runtimeLease = certificateStore.AcquireRuntimeLease();
NativeTrustAuthority trust;
try
{
    if (!File.Exists(Path.Combine(certificateStore.IdentityDirectory, "native-trust-v2.json")))
    {
        Console.Error.WriteLine("Native identity has not been provisioned. Run elevated setup or the development identity provisioning command, then start Native normally.");
        Environment.ExitCode = 20;
        return;
    }
    trust = new(certificateStore.IdentityDirectory, MachineTrustKeys.Open, audit: audit);
}
catch (Exception error) when (error is UnauthorizedAccessException or IOException or System.Security.Cryptography.CryptographicException)
{
    Console.Error.WriteLine($"Native identity could not be opened: {error.Message}");
    Console.Error.WriteLine("Check the configured data directory and runtime account. Do not delete an established identity to bypass this check.");
    Environment.ExitCode = 20;
    return;
}
using NativeTrustAuthority registrations = trust;
using ServingCertificateLifetime servingLifetime = new(registrations);
using System.Security.Cryptography.X509Certificates.X509Certificate2 serverCertificate = registrations.ServingCertificate();
foreach (string providerDirectory in new[] { certificateStore.IdentityDirectory, Path.Combine(certificateStore.IdentityDirectory, "claude") })
    foreach (string keyDirectory in new[] { "chat-signing", "chat-encryption" })
        new AgentCertificateStore(Path.Combine(providerDirectory, keyDirectory), encryption: keyDirectory == "chat-encryption").MigrateExistingIdentity();
if (initializeIdentityOnly)
{
    Console.WriteLine(Path.Combine(certificateStore.IdentityDirectory, "native-trust-v2.json"));
    return;
}
int[] ports = [agentOptions.Endpoints.ManagementPort, agentOptions.Endpoints.GrpcPort, agentOptions.Endpoints.RegistrationPort];
if (ports.Any(port => port is < 1 or > 65535) || ports.Distinct().Count() != ports.Length)
    throw new InvalidOperationException("Management, gRPC, and registration require distinct ports between 1 and 65535.");
builder.Services.AddSingleton(s =>
{
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return new ChatRuntime(certificateStore.IdentityDirectory, agentOptions.Endpoints, s.GetRequiredService<ILogger<ChatRuntime>>())
        { IsControllerActive = registrations.IsActive };
});
builder.Services.AddHostedService(s =>
{
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return s.GetRequiredService<ChatRuntime>();
});

builder.Services.AddSingleton(s =>
{
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return new ClaudeChatRuntime(certificateStore.IdentityDirectory,
        agentOptions.Endpoints, s.GetRequiredService<ILogger<ChatRuntime>>())
        { IsControllerActive = registrations.IsActive };
});
builder.Services.AddHostedService(s =>
{
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return s.GetRequiredService<ClaudeChatRuntime>();
});
builder.Services.AddSingleton(s => {
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return new DirectChatRuntime(certificateStore.IdentityDirectory,
        agentOptions.Endpoints, s.GetRequiredService<ILogger<ChatRuntime>>()) { IsControllerActive = registrations.IsActive };
});
builder.Services.AddHostedService(s => {
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return s.GetRequiredService<DirectChatRuntime>();
});
builder.Services.AddHostedService(s => {
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return new ControllerRevocationWorker(registrations,
        s.GetRequiredService<ChatRuntime>(), s.GetRequiredService<ClaudeChatRuntime>(),
        s.GetRequiredService<ILogger<ControllerRevocationWorker>>(), s.GetRequiredService<DirectChatRuntime>());
});


builder.WebHost.ConfigureKestrel(options =>
{
    options.Limits.MaxRequestBodySize = 2 * 1024 * 1024;
    options.Listen(IPAddress.Parse(agentOptions.Endpoints.RegistrationBindAddress), agentOptions.Endpoints.RegistrationPort, listen =>
    {
        listen.Protocols = HttpProtocols.Http1AndHttp2;
        listen.UseHttps(https =>
        {
            https.ServerCertificate = serverCertificate;
            https.ServerCertificateSelector = (_, _) => servingLifetime.Current();
            https.ClientCertificateMode = ClientCertificateMode.AllowCertificate;
            https.ClientCertificateValidation = (certificate, _, _) => {
                bool accepted = registrations.Authenticate(certificate) is not null;
                if (!accepted) audit.Denied(AuditAction.AuthenticationDenied);
                return accepted;
            };
        });
    });
    options.ListenLocalhost(agentOptions.Endpoints.ManagementPort, listen =>
    {
        listen.Protocols = HttpProtocols.Http1AndHttp2;
        listen.UseHttps(https =>
        {
            https.ServerCertificate = serverCertificate;
            https.ServerCertificateSelector = (_, _) => servingLifetime.Current();
        });
    });
    options.Listen(
        IPAddress.Parse(agentOptions.Endpoints.GrpcBindAddress),
        agentOptions.Endpoints.GrpcPort,
        listen =>
    {
        listen.Protocols = HttpProtocols.Http2;
        listen.UseHttps(https =>
        {
            https.ServerCertificate = serverCertificate;
            https.ServerCertificateSelector = (_, _) => servingLifetime.Current();
            https.ClientCertificateMode = ClientCertificateMode.RequireCertificate;
            https.ClientCertificateValidation = (certificate, _, _) => {
                bool accepted = registrations.Authenticate(certificate) is { Role: "application" };
                if (!accepted) audit.Denied(AuditAction.AuthenticationDenied);
                return accepted;
            };
        });
    });
});

builder.Services.AddSingleton<LocalStorageAccessService>();
builder.Services.AddHostedService(services =>
{
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return services.GetRequiredService<LocalStorageAccessService>();
});
builder.Services.AddSingleton(agentOptions.Endpoints);
builder.Services.AddSingleton(TimeProvider.System);
builder.Services.AddSingleton(registrations);
builder.Services.AddSingleton(audit);
builder.Services.AddHostedService<AuditLifecycle>();
builder.Services.AddRateLimiter(options =>
{
    options.RejectionStatusCode = StatusCodes.Status429TooManyRequests;
    options.AddFixedWindowLimiter("chat", limiter =>
    {
        limiter.PermitLimit = 60; limiter.Window = TimeSpan.FromMinutes(1); limiter.QueueLimit = 0;
    });
    options.AddFixedWindowLimiter("pairing", limiter =>
    {
        limiter.PermitLimit = 30;
        limiter.Window = TimeSpan.FromMinutes(1);
        limiter.QueueLimit = 0;
    });
});
builder.Services.AddHostedService<RegistrationAdminService>(services => {
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return new RegistrationAdminService(registrations, services.GetRequiredService<ILogger<RegistrationAdminService>>(),
        () => {
            if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
            return new WindowsCredentialBroker().ListEncryptionKeys();
        }, () => {
            if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
            new WindowsCredentialBroker(registrations.InstanceId).RemoveOwnedCredentials();
            AgentCertificateStore.RemoveStoredKeys(certificateStore.IdentityDirectory);
            return new { removed = true };
        });
});
builder.Services.AddHostedService<LocalIdentityService>(services =>
{
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return new LocalIdentityService(serverCertificate, agentOptions.Endpoints.ManagementPort,
        services.GetRequiredService<ILogger<LocalIdentityService>>(), servingLifetime.Current);
});
builder.Services.AddSingleton<ApplicationAuthorizationPolicy>();
builder.Services.AddSingleton<GatewayIdentityInterceptor>();
string legacySourceState = Path.Combine(agentOptions.DataDirectory, "agent-state.json");
string legacySourceRecovery = legacySourceState + ".previous";
string legacyMigrationInput = File.Exists(legacySourceState) ? legacySourceState : legacySourceRecovery;
IReadOnlyList<StorageSource> migrationSources = LegacyStorageSourceMigration.Read(legacyMigrationInput);
builder.Services.AddSingleton<IStorageSourceRepository>(
    new InMemoryStorageSourceRepository(registrations.InstanceId, migrationSources, () =>
    {
        if (File.Exists(legacySourceState)) File.Delete(legacySourceState);
        if (File.Exists(legacySourceRecovery)) File.Delete(legacySourceRecovery);
    }));
builder.Services.AddSingleton<IWritableCredentialBroker>(_ =>
{
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return new WindowsCredentialBroker(registrations.InstanceId);
});
builder.Services.AddSingleton<ICredentialBroker>(services => services.GetRequiredService<IWritableCredentialBroker>());
builder.Services.AddSingleton<IStorageBindingService>(services => new WindowsStorageBindingService(
    services.GetRequiredService<ICredentialBroker>()));
builder.Services.AddSingleton<RuntimeConfigurationRequest>();
builder.Services.AddSingleton<StorageSourceManager>();
builder.Services.AddSingleton<StorageFileAccess>();
builder.Services.AddSingleton<StorageChangeMonitor>();
builder.Services.AddSingleton<IStorageSourceManager>(services =>
    services.GetRequiredService<StorageSourceManager>());
builder.Services.AddSingleton<IStorageSourceCatalog>(services =>
    services.GetRequiredService<StorageSourceManager>());
builder.Services.AddSingleton<IFileAuthorizationService, WindowsFileAuthorizationService>();
builder.Services.AddSingleton<IChatIdentityResolver, ChatIdentityResolver>();
builder.Services.AddSingleton(s => {
    if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException();
    return new DocumentBrowserSessions(certificateStore.IdentityDirectory,
        s.GetRequiredService<ClaudeChatRuntime>(), registrations.IsActive, s.GetRequiredService<ChatRuntime>(), s.GetRequiredService<DirectChatRuntime>());
});
builder.Services.AddSingleton<CredentialAuthorizationService>();
builder.Services.AddHostedService(services => services.GetRequiredService<CredentialAuthorizationService>());
builder.Services.ConfigureHttpJsonOptions(options =>
{
    options.SerializerOptions.Converters.Add(new JsonStringEnumConverter());
});
builder.Services.AddGrpc(options =>
{
    options.Interceptors.Add<GatewayIdentityInterceptor>();
    options.MaxReceiveMessageSize = 1024 * 1024;
    options.MaxSendMessageSize = 1024 * 1024;
});
builder.Services
    .AddGrpcHealthChecks(options =>
        options.Services.Map(
            "rokorag.native.v1.AgentControl",
            registration => registration.Name == "agent-state"))
    .AddCheck<AgentStateHealthCheck>("agent-state");

WebApplication app = builder.Build();
await app.Services
    .GetRequiredService<IStorageSourceRepository>()
    .InitializeAsync(CancellationToken.None);
app.UseMiddleware<PortBoundaryMiddleware>();
// Recheck trust on every request, including existing HTTP/2 connections.
app.UseMiddleware<NativeTrustMiddleware>();
ChatRuntime.Map(app);
DocumentBrowserSessions.Map(app);
app.UseRateLimiter();
app.MapRokoRAGManagementEndpoints();
app.MapNativeTrust();
app.MapHealthChecks("/management/health/ready", new Microsoft.AspNetCore.Diagnostics.HealthChecks.HealthCheckOptions
{
    Predicate = registration => registration.Name == "agent-state"
});
app.MapGrpcService<AgentControlGrpcService>();
app.MapGrpcService<StorageDataGrpcService>();
app.MapGrpcService<FileAuthorizationGrpcService>();
app.MapGrpcService<AuditGrpcService>();
app.MapGrpcService<ProviderCredentialGrpcService>();
app.MapGrpcService<EncryptionKeyGrpcService>();
app.MapGrpcHealthChecksService();
app.Run();
