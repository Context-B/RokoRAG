// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Security.Cryptography.X509Certificates;
using System.Security.Cryptography;
using System.Text.Json;
using Microsoft.AspNetCore.RateLimiting;
using OpenIddict.Abstractions;
using OpenIddict.Validation;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Management;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Host;

public sealed record ChatDeployment(string Mode, string Issuer = "", int Port = 7447, string RedirectUri = "", string TunnelResource = "", string IdentityMode = "", string ApprovedClients = "[]", WindowsDesktopOptions? WindowsAuthentication = null, bool PublicOAuth = false);
public sealed record SavedChatDeployment(ChatDeployment Configuration);

/// <summary>Deployment-owned configuration; Native-owned keys, consent and access decisions.</summary>
[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public class ChatRuntime(string directory, AgentEndpointOptions endpoints, ILogger<ChatRuntime> logger,
    string approvalPipeName = ChatLocalApproval.PipeName, string provider = "openai", string? ownerDirectory = null) : IHostedService
{
    private static readonly SemaphoreSlim sharedIdentityGate = new(1);
    private readonly SemaphoreSlim gate = new(1);
    private WebApplication? host;
    private WindowsDesktopAuthentication? windowsAuthentication;
    private WindowsMcpAuthentication? windowsMcp;
    private X509Certificate2? signing;
    private X509Certificate2? encryption;
    private SavedChatDeployment? saved;
    private EnterpriseChatIdentity? enterprise;
    private readonly SemaphoreSlim identityGate = new(1);
    private string SharedDirectory => provider == "direct" ? directory : ownerDirectory ?? directory;
    private string EnterprisePath => Path.Combine(SharedDirectory, "enterprise-chat.json");
    private string LegacyEnterprisePath => Path.Combine(SharedDirectory, "claude", "enterprise-chat.json");
    private string? loadedSharedGeneration;
    private string CurrentSharedGeneration() => File.Exists(EnterprisePath)
        ? Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(EnterprisePath))) : "default";
    private string EnterpriseGenerationPath => Path.Combine(directory, "enterprise-generation.txt");
    private string ConfigurationPath => Path.Combine(directory, "chat-deployment.json");
    public string PublicOrigin => saved?.Configuration.Issuer.TrimEnd('/') ?? "";
    private string DisconnectedPath => Path.Combine(directory, "application-disconnected");
    public Func<Guid, bool> IsControllerActive { get; init; } = _ => true;
    private Guid? sessionPairing;
    private string SessionPath => Path.Combine(directory, "chat-session-pairing");
    private bool SessionActive => sessionPairing is { } id && IsControllerActive(id);
    private bool IsReady => host is not null &&
        host.Lifetime.ApplicationStarted.IsCancellationRequested &&
        !host.Lifetime.ApplicationStopping.IsCancellationRequested;

    public async Task StartAsync(CancellationToken cancellationToken)
    {
        Directory.CreateDirectory(directory);
        if (!File.Exists(ConfigurationPath)) return;
        saved = JsonSerializer.Deserialize<SavedChatDeployment>(await File.ReadAllTextAsync(ConfigurationPath, cancellationToken))
            ?? throw new InvalidOperationException("Invalid saved chat configuration.");
        sessionPairing = File.Exists(SessionPath) && Guid.TryParse(File.ReadAllText(SessionPath), out var id) ? id : null;
        if (File.Exists(DisconnectedPath) || !SessionActive) return;
        try
        {
            Validate(saved.Configuration);
            await StartHost(saved.Configuration, cancellationToken);
        }
        catch (Exception error)
        {
            logger.LogError("Chat host unavailable ({ErrorType}); paired deployment can retry configuration.", error.GetType().Name);
            await StopHost(CancellationToken.None);
        }
    }

    private void Validate(ChatDeployment configuration)
    {
        if (configuration.Mode is not ("disabled" or "native_single_user"))
            throw new ArgumentException("Only native_single_user chat authorization is implemented.");
        if (configuration.IdentityMode is not ("native_single_user" or "entra" or "okta") ||
            (provider == "openai" && configuration.IdentityMode == "okta" && configuration.Mode != "disabled"))
            throw new ArgumentException("Deployment must explicitly select chat identity mode.");
        if (configuration.Mode == "disabled") return;
        if (configuration.WindowsAuthentication is { } windows)
        {
            WindowsDesktopAuthentication.Validate(windows);
            if (provider is not ("claude" or "direct") || new[] { endpoints.ManagementPort,
                endpoints.GrpcPort, endpoints.RegistrationPort, configuration.Port }.Contains(windows.Port))
                throw new ArgumentException("Windows authentication requires a separate listener for Claude or direct MCP.");
        }
        new ChatAuthenticationOptions { Provider = provider, Enabled = true, Issuer = configuration.Issuer,
            Port = configuration.Port, RedirectUri = configuration.RedirectUri, TunnelResource = configuration.TunnelResource,
            PublicOAuth = configuration.PublicOAuth, ApprovedClients = configuration.ApprovedClients }.Validate();
        if (new[] { endpoints.ManagementPort, endpoints.GrpcPort, endpoints.RegistrationPort }.Contains(configuration.Port))
            throw new ArgumentException("Chat requires a separate loopback port.");
    }

    public async Task Disconnect(Guid controller)
    {
        await gate.WaitAsync();
        try
        {
            if (sessionPairing != controller) return;
            // Persist before stopping so a restart cannot reactivate the host.
            await File.WriteAllTextAsync(DisconnectedPath, controller.ToString());
            await StopHost(CancellationToken.None);
            File.Delete(Path.Combine(directory, "chat-grant.v1"));
            if (provider == "direct") File.Delete(Path.Combine(directory, "chat-grant.v1.connections"));
            await File.WriteAllTextAsync(EnterpriseGenerationPath, Guid.NewGuid().ToString("N"));
        }
        finally { gate.Release(); }
    }

    public async Task<object> Configure(Guid controller, ChatDeployment configuration, CancellationToken cancellationToken)
    {
        Validate(configuration);
        Directory.CreateDirectory(directory);
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (!IsControllerActive(controller)) throw new UnauthorizedAccessException("Application pairing is revoked.");
            if (sessionPairing != controller)
            {
                await StopHost(cancellationToken);
                File.Delete(Path.Combine(directory, "chat-grant.v1"));
                if (provider == "direct") File.Delete(Path.Combine(directory, "chat-grant.v1.connections"));
                await File.WriteAllTextAsync(EnterpriseGenerationPath, Guid.NewGuid().ToString("N"), cancellationToken);
            }
            if (!File.Exists(DisconnectedPath) && sessionPairing == controller && saved?.Configuration == configuration && (IsReady || configuration.Mode == "disabled"))
                return Status(configuration);
            if (saved?.Configuration.IdentityMode != configuration.IdentityMode)
            {
                host?.Services.GetService<ChatLocalApproval>()?.Revoke();
                File.Delete(Path.Combine(directory, "chat-grant.v1"));
                if (provider == "direct") File.Delete(Path.Combine(directory, "chat-grant.v1.connections"));
            }
            await StopHost(cancellationToken); // Reconfiguration revokes sessions before changing trust.
            var next = new SavedChatDeployment(configuration);
            string temporary = ConfigurationPath + ".tmp";
            await File.WriteAllTextAsync(temporary, JsonSerializer.Serialize(next), cancellationToken);
            File.Move(temporary, ConfigurationPath, true);
            saved = next;
            await File.WriteAllTextAsync(SessionPath + ".tmp", controller.ToString(), cancellationToken);
            File.Move(SessionPath + ".tmp", SessionPath, true);
            sessionPairing = controller;
            File.Delete(DisconnectedPath);
            try { await StartHost(configuration, cancellationToken); }
            catch { await StopHost(CancellationToken.None); throw; }
            return Status(configuration);
        }
        finally { gate.Release(); }
    }

    private object Status(ChatDeployment configuration) => new
    {
        mode = configuration.Mode, identityMode = configuration.IdentityMode,
        ready = configuration.Mode == "disabled" || IsReady,
        issuer = configuration.Issuer, port = configuration.Port,
        redirectUri = configuration.RedirectUri, tunnelResource = configuration.TunnelResource,
        publicOAuth = configuration.PublicOAuth,
        localClientId = ChatAuthentication.LocalClientId, approvedClients = configuration.ApprovedClients,
        windowsAuthentication = configuration.WindowsAuthentication
    };

    private async Task StartHost(ChatDeployment configuration, CancellationToken cancellationToken)
    {
        if (!SessionActive)
            throw new UnauthorizedAccessException("Application pairing is revoked.");
        if (configuration.Mode == "disabled") return;
        var options = new ChatAuthenticationOptions { Provider = provider, Enabled = true, Issuer = configuration.Issuer,
            Port = configuration.Port, RedirectUri = configuration.RedirectUri, TunnelResource = configuration.TunnelResource,
            PublicOAuth = configuration.PublicOAuth, ApprovedClients = configuration.ApprovedClients };
        signing = new AgentCertificateStore(Path.Combine(directory, "chat-signing")).LoadOrCreate();
        encryption = new AgentCertificateStore(Path.Combine(directory, "chat-encryption"), encryption: true).LoadOrCreate();
        await RefreshIdentity(cancellationToken);
        string ownerFile = Path.Combine(ownerDirectory ?? directory, "chat-owner.txt");
        string? owner = File.Exists(ownerFile) ? (await File.ReadAllTextAsync(ownerFile, cancellationToken)).Trim() : null;
        var builder = WebApplication.CreateBuilder(new WebApplicationOptions { Args = [], ContentRootPath = directory });
        builder.Logging.ClearProviders(); // Do not log OAuth request URLs, codes or tokens.
        builder.WebHost.ConfigureKestrel(k => k.ListenLocalhost(options.Port));
        ChatAuthentication.Configure(builder, options, directory, signing, owner, ownerFile, approvalPipeName, encryption);
        builder.Services.AddRateLimiter(o => o.AddFixedWindowLimiter("chat", l =>
        { l.PermitLimit = 60; l.Window = TimeSpan.FromMinutes(1); l.QueueLimit = 0; }));
        host = builder.Build();
        // This listener is loopback only. The issuer identifies tokens; it need not resolve
        // publicly for an API-tunnel client obtaining tokens on the Native machine.
        host.Use(async (context, next) =>
        {
            if (!SessionActive)
            { context.Response.StatusCode = 403; return; }
            context.Request.Scheme = "https";
            context.Request.Host = HostString.FromUriComponent(new Uri(options.Issuer));
            context.Response.Headers.CacheControl = "no-store";
            await next(context);
        });
        host.UseAuthentication();
        host.UseRateLimiter();
        await ChatAuthentication.InitializeAsync(host, options);
        ChatAuthentication.Map(host, options);
        host.MapGet("/local-info", () => Results.Ok(new
        {
            issuer = options.Issuer, resource = options.Resource,
            clientId = ChatAuthentication.LocalClientId, redirectUri = ChatAuthentication.LocalRedirect,
            scope = ChatAuthentication.Scope
        }));
        await host.StartAsync(cancellationToken);
        if (provider is "claude" or "direct")
            windowsMcp = new WindowsMcpAuthentication(options.Resource, () => SessionActive && IsReady);
        if (configuration.WindowsAuthentication is { } windows)
        {
            windowsAuthentication = new WindowsDesktopAuthentication(windows, options.Resource,
                () => SessionActive && IsReady);
            await windowsAuthentication.StartAsync(cancellationToken);
        }
    }

    private async Task RefreshIdentity(CancellationToken ct)
    {
        await identityGate.WaitAsync(ct);
        try
        {
            await sharedIdentityGate.WaitAsync(ct);
            try
            {
                Directory.CreateDirectory(SharedDirectory);
                if (!File.Exists(EnterprisePath) && File.Exists(LegacyEnterprisePath))
                    File.Copy(LegacyEnterprisePath, EnterprisePath);
                string generation = CurrentSharedGeneration();
                if (enterprise is not null && loadedSharedGeneration == generation)
                { ValidateSeparateAudience(enterprise.Settings); return; }
                var settings = File.Exists(EnterprisePath)
                    ? JsonSerializer.Deserialize<EnterpriseChatSettings>(await File.ReadAllTextAsync(EnterprisePath, ct))
                    : new EnterpriseChatSettings();
                if (settings is null || (provider != "claude" && saved?.Configuration.IdentityMode == "okta"))
                    throw new InvalidOperationException("Unsupported shared chat identity configuration.");
                settings = settings with { Mode = saved?.Configuration.IdentityMode ?? "" };
                ValidateSeparateAudience(settings);
                if (!File.Exists(EnterpriseGenerationPath))
                    await File.WriteAllTextAsync(EnterpriseGenerationPath, Guid.NewGuid().ToString("N"), ct);
                if (loadedSharedGeneration is not null)
                {
                    if (enterprise?.Settings.Mode != settings.Mode ||
                        (settings.Mode == "entra" && (enterprise.Settings.TenantId != settings.TenantId ||
                        enterprise.Settings.ClientId != settings.ClientId)))
                        host?.Services.GetRequiredService<ChatLocalApproval>().Revoke();
                    await File.WriteAllTextAsync(EnterpriseGenerationPath, Guid.NewGuid().ToString("N"), ct);
                }
                var replacement = new EnterpriseChatIdentity(settings, new WindowsCredentialBroker(),
                    signing ?? throw new InvalidOperationException("Chat signing key unavailable."),
                    saved?.Configuration.Issuer ?? "",
                    new ChatAuthenticationOptions { Provider = provider, Issuer = saved?.Configuration.Issuer ?? "",
                        TunnelResource = saved?.Configuration.TunnelResource ?? "" }.Resource,
                    replayDatabase: Path.Combine(directory, "enterprise-replay.db"),
                    generation: await File.ReadAllTextAsync(EnterpriseGenerationPath, ct));
                var previous = enterprise;
                enterprise = replacement;
                loadedSharedGeneration = generation;
                previous?.Dispose();
            }
            finally { sharedIdentityGate.Release(); }
        }
        finally { identityGate.Release(); }
    }

    public async Task<IResult> Check(ChatAuthentication.ChatCheck request, StorageFileAccess? files, CancellationToken cancellationToken)
    {
        if (string.IsNullOrWhiteSpace(request.Token)) return Results.Unauthorized();
        if (request.Token.StartsWith(WindowsDesktopSessions.Prefix, StringComparison.Ordinal))
        {
            string? sid = windowsMcp?.ResolveSid(request.Token) ?? windowsAuthentication?.ResolveSid(request.Token);
            if (files is not null || request.DocumentAuthorizationStub || sid is null) return Results.Unauthorized();
            return request.IncludeWindowsIdentity
                ? Results.Ok(new { active = true, windowsSid = sid })
                : Results.Ok(new { active = true });
        }
        if (saved is null) return Results.StatusCode(503);
        if (!SessionActive) return Results.Unauthorized();
        try { await RefreshIdentity(cancellationToken); }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException)
        { return Results.StatusCode(503); }
        if (enterprise?.Enabled == true)
        {
            if (files is not null || request.DocumentAuthorizationStub) return Results.BadRequest();
            return await ResolveSidAsync(request.Token, cancellationToken) is null ? Results.Unauthorized() : Results.Ok(new { active = true });
        }
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (!IsReady || host is null) return Results.StatusCode(503);
            if (string.IsNullOrEmpty(request.Token) || request.Token.Length > 16384 || request.Token.Any(char.IsWhiteSpace))
                return Results.Unauthorized();
            var approvals = host.Services.GetRequiredService<ChatLocalApproval>();
            System.Security.Claims.ClaimsPrincipal principal;
            try
            {
                principal = await host.Services.GetRequiredService<OpenIddictValidationService>()
                    .ValidateAccessTokenAsync(request.Token, cancellationToken);
            }
            catch (OpenIddictExceptions.ProtocolException) { return Results.Unauthorized(); }
            string? subject = principal.GetClaim(OpenIddictConstants.Claims.Subject);
            if (!AcceptsTokenClient(principal) || !principal.HasScope(ChatAuthentication.Scope) || !approvals.IsActive(subject, principal.GetClaim("rokorag_client"))) return Results.Unauthorized();
            if (files is null)
            {
                string? userSid = approvals.UserSid(subject);
                return userSid is null || loadedSharedGeneration != CurrentSharedGeneration()
                    ? Results.Unauthorized() : request.IncludeWindowsIdentity
                        ? Results.Ok(new { active = true, windowsSid = userSid })
                        : Results.Ok(new { active = true });
            }
            if (request.Files is null || request.Files.Length > 100) return Results.BadRequest();
            var decisions = new List<bool>();
            foreach (var file in request.Files)
            {
                if (!Guid.TryParse(file.SourceId, out var source)) return Results.BadRequest();
                bool allowed = false;
                try { allowed = approvals.AsUser(subject!, () => files.CanReadLocalFile(source, file.Path, file.Identity)); }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException) { }
                decisions.Add(allowed);
            }
            return approvals.IsActive(subject, principal.GetClaim("rokorag_client")) && loadedSharedGeneration == CurrentSharedGeneration()
                ? Results.Ok(new { decisions }) : Results.Unauthorized();
        }
        finally { gate.Release(); }
    }

    public sealed record ApprovalRequest(string Code);

    private bool AcceptsTokenClient(System.Security.Claims.ClaimsPrincipal principal) =>
        new ChatAuthenticationOptions { Provider = provider, ApprovedClients = saved?.Configuration.ApprovedClients ?? "[]" }
              .AcceptsClient(principal.GetClaim("rokorag_client"));

    private void ValidateSeparateAudience(EnterpriseChatSettings settings)
    {
        if (settings.Mode != "entra") return;
        string root = ownerDirectory ?? directory;
        string other = provider == "direct" ? Path.Combine(root, "enterprise-chat.json") :
            Path.Combine(root, "direct", "enterprise-chat.json");
        if (!File.Exists(other)) return;
        var previous = JsonSerializer.Deserialize<EnterpriseChatSettings>(File.ReadAllText(other));
        if (previous is not null && string.Equals(previous.ClientId, settings.ClientId, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Direct HTTPS access requires a separate Entra API application.");
    }

    public Task<string?> ResolveSidAsync(string token, CancellationToken ct) => ResolveIdentity(token, ct, false);
    public Task<IReadOnlyList<RokoRAG.Agent.FileAuthz.FileAuthorizationDecision>?> AuthorizeWindowsAsync(string token,
        IReadOnlyList<RokoRAG.Agent.FileAuthz.FileAuthorizationRequest> files, CancellationToken ct)
    {
        if (!token.StartsWith(WindowsDesktopSessions.Prefix, StringComparison.Ordinal))
            return Task.FromResult<IReadOnlyList<RokoRAG.Agent.FileAuthz.FileAuthorizationDecision>?>(null);
        return Authorize();
        async Task<IReadOnlyList<RokoRAG.Agent.FileAuthz.FileAuthorizationDecision>?> Authorize() =>
            windowsMcp?.ResolveSid(token) is not null ? await windowsMcp.AuthorizeAsync(token, files, ct) :
            await (windowsAuthentication ?? throw new UnauthorizedAccessException()).AuthorizeAsync(token, files, ct);
    }
    public Task<string?> ResolveBrowserSidAsync(string token, CancellationToken ct) => ResolveIdentity(token, ct, true);

    private async Task<string?> ResolveIdentity(string token, CancellationToken ct, bool browser)
    {
        if (token?.StartsWith(WindowsDesktopSessions.Prefix, StringComparison.Ordinal) == true)
            return browser ? null : windowsMcp?.ResolveSid(token) ?? windowsAuthentication?.ResolveSid(token);
        if (!SessionActive || !IsReady || host is null || string.IsNullOrWhiteSpace(token) || token.Length > 16384) return null;
        try { await RefreshIdentity(ct); }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException)
        { return null; }
        var current = enterprise;
        try
        {
            if (current?.Enabled == true)
            {
                string sid = await current.Resolve(token, ct, provider != "direct" ? null : jwt =>
                    jwt.TryGetClaim("azp", out var client) && (browser ? client.Value == current.Settings.ClientId :
                    DirectChatClients.Parse(saved!.Configuration.ApprovedClients).Any(c => c.Enabled &&
                        string.Equals(c.EntraClientId, client.Value, StringComparison.OrdinalIgnoreCase))));
                return ReferenceEquals(current, enterprise) && SessionActive && IsReady &&
                    loadedSharedGeneration == CurrentSharedGeneration() ? sid : null;
            }
            var principal = await host.Services.GetRequiredService<OpenIddictValidationService>().ValidateAccessTokenAsync(token, ct);
            return SessionActive && AcceptsTokenClient(principal) && loadedSharedGeneration == CurrentSharedGeneration() && principal.HasScope(ChatAuthentication.Scope)
                && host.Services.GetRequiredService<ChatLocalApproval>().IsActive(principal.GetClaim(OpenIddictConstants.Claims.Subject), principal.GetClaim("rokorag_client"))
                ? host.Services.GetRequiredService<ChatLocalApproval>().UserSid(principal.GetClaim(OpenIddictConstants.Claims.Subject)) : null;
        }
        catch (Exception error) when (error is UnauthorizedAccessException or HttpRequestException or JsonException or
            KeyNotFoundException or CredentialUnavailableException or OpenIddictExceptions.ProtocolException or TaskCanceledException or ObjectDisposedException or InvalidOperationException or IOException)
        { return null; }
    }

    public async Task<EnterpriseChatSettings> BrowserSettings(CancellationToken ct)
    {
        if (!SessionActive || !IsReady) throw new InvalidOperationException("Chat identity unavailable.");
        await RefreshIdentity(ct);
        return enterprise?.Settings ?? throw new InvalidOperationException("Chat identity unavailable.");
    }

    public string? ApproveBrowserOwner() => SessionActive && IsReady
        ? host?.Services.GetRequiredService<ChatLocalApproval>().ApproveBrowserOwner() : null;

    public async Task<IResult> EnterpriseConfiguration(Guid controller, EnterpriseChatConfiguration? value, CancellationToken ct)
    {
        await gate.WaitAsync(ct);
        try
        {
            if (!IsControllerActive(controller)) return Results.NotFound();
            await sharedIdentityGate.WaitAsync(ct);
            EnterpriseChatSettings current;
            try
            {
                Directory.CreateDirectory(SharedDirectory);
                if (!File.Exists(EnterprisePath) && File.Exists(LegacyEnterprisePath))
                    File.Copy(LegacyEnterprisePath, EnterprisePath);
                current = File.Exists(EnterprisePath)
                    ? JsonSerializer.Deserialize<EnterpriseChatSettings>(await File.ReadAllTextAsync(EnterprisePath, ct))
                        ?? throw new InvalidOperationException("Invalid chat identity settings.")
                    : new EnterpriseChatSettings();
                if (value is not null)
                {
                    if (saved?.Configuration.IdentityMode == "native_single_user")
                        return Results.BadRequest(new { error = "identity_settings_read_only" });
                    if (saved is null)
                        return Results.BadRequest(new { error = "identity_mode_unavailable" });
                    EnterpriseChatIdentity.ValidateSettings(value.Settings);
                    ValidateSeparateAudience(value.Settings);
                    if (value.Settings.Mode != "entra" &&
                        !(provider == "claude" && current.Mode == "okta" && value.Settings.Mode == "okta"))
                        return Results.BadRequest(new { error = "identity_mode_is_deployment_owned" });
                    if (saved?.Configuration.IdentityMode is "entra" or "okta" &&
                        value.Settings.Mode != saved.Configuration.IdentityMode)
                        return Results.BadRequest(new { error = "identity_provider_mismatch" });
                    if (value.Settings.Mode == "entra") value = value with { Settings = value.Settings with
                        { TenantId = Guid.Parse(value.Settings.TenantId).ToString(), ClientId = Guid.Parse(value.Settings.ClientId).ToString() } };
                    var broker = new WindowsCredentialBroker();
                    if (value.Settings.Mode != "native_single_user")
                    {
                        foreach (bool managed in value.Settings.Mode == "okta" ? new[] { false, true } : new[] { false })
                        {
                            string secret = (managed ? value.ManagedSecret : value.Secret).Trim();
                            var key = EnterpriseChatIdentity.SecretKey(value.Settings, managed);
                            if (secret.Length != 0) await broker.StoreAsync(key, "RokoRAG", System.Text.Encoding.UTF8.GetBytes(secret), ct);
                            else
                            {
                                try { await using var lease = await broker.AcquireAsync(key, ct); }
                                catch (CredentialUnavailableException) when (!managed && current.Mode == "entra" &&
                                    value.Settings.Mode == "entra" && current.TenantId == value.Settings.TenantId &&
                                    current.ClientId == value.Settings.ClientId)
                                {
                                    await using var previous = await broker.AcquireAsync(EnterpriseChatIdentity.SecretKey(current), ct);
                                    await broker.StoreAsync(key, "RokoRAG", previous.Secret.Span.ToArray(), ct);
                                }
                            }
                        }
                    }
                    if (current != value.Settings)
                    {
                        await File.WriteAllTextAsync(EnterprisePath + ".tmp", JsonSerializer.Serialize(value.Settings), ct);
                        File.Move(EnterprisePath + ".tmp", EnterprisePath, true);
                        current = value.Settings;
                    }
                }
            }
            finally { sharedIdentityGate.Release(); }
            if (value is not null && !IsReady && saved?.Configuration.Mode != "disabled")
                await StartHost(saved!.Configuration, ct);
            else if (value is not null && IsReady) await RefreshIdentity(ct);
            return Results.Ok(current with { Mode = saved?.Configuration.IdentityMode ?? "native_single_user" });
        }
        catch (Exception error) when (error is ArgumentException or CredentialUnavailableException)
        { return Results.BadRequest(new { error = "invalid_identity_configuration" }); }
        finally { gate.Release(); }
    }

    public async Task<IResult> Approve(Guid controller, ApprovalRequest request, CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (saved is null || !IsControllerActive(controller)) return Results.Unauthorized();
            if (!IsReady || host is null) return Results.StatusCode(503);
            await RefreshIdentity(cancellationToken);
            if (enterprise?.Enabled == true) return Results.BadRequest();
            if (request.Code is null || !host.Services.GetRequiredService<ChatLocalApproval>().ApproveFromConsole(request.Code))
                return Results.Conflict(new { error = "CHAT_APPROVAL_DENIED" });
            return Results.Ok(new { approved = true });
        }
        finally { gate.Release(); }
    }

    public sealed record OAuthRequest(string Operation, string? Body);

    public sealed record ConnectionRequest(string Operation, string? Id = null, string? Name = null);
    public async Task<IResult> Connections(Guid controller, ConnectionRequest request, CancellationToken ct)
    {
        await gate.WaitAsync(ct);
        try
        {
            if (provider != "direct" || saved is null || !IsControllerActive(controller)) return Results.Unauthorized();
            if (!IsReady || host is null) return Results.StatusCode(503);
            await RefreshIdentity(ct);
            if (enterprise?.Enabled == true) return Results.BadRequest();
            var approvals = host.Services.GetRequiredService<ChatLocalApproval>();
            if (request.Operation == "list") return Results.Ok(new {
                connections = approvals.Connections().Select(g => new { g.Id, g.Name, g.AuthorizedAt }),
                legacyApproval = approvals.LegacyDirectApproval
            });
            if (!Guid.TryParseExact(request.Id, "N", out _)) return Results.BadRequest();
            bool changed = request.Operation switch {
                "rename" => approvals.RenameConnection(request.Id!, request.Name ?? ""),
                "revoke" => approvals.RevokeConnection(request.Id!),
                _ => false
            };
            return changed ? Results.Ok(new { changed = true }) : Results.NotFound();
        }
        catch (ArgumentException) { return Results.BadRequest(); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { return Results.StatusCode(503); }
        finally { gate.Release(); }
    }

    // Fixed operations only: a paired controller cannot use this as a general HTTP proxy.
    public async Task<IResult> OAuth(Guid controller, OAuthRequest request, CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (saved is null || controller != sessionPairing || !SessionActive || !IsControllerActive(controller)) return Results.Unauthorized();
            if (!IsReady || saved is null) return Results.StatusCode(503);
            if (request.Operation == "windows")
            {
                if (windowsMcp is null) return Results.NotFound();
                var reply = windowsMcp.Process(request.Body);
                return Results.Ok(new { status = reply.Status, body = reply.Body });
            }
            await RefreshIdentity(cancellationToken);
            if (enterprise?.Enabled == true)
            {
                if (request.Operation == "metadata") return Results.Ok(new { status = 200, body = enterprise.Metadata() });
                if (request.Operation == "resource") return Results.Ok(new { status = 200, body = new
                {
                    resource = new ChatAuthenticationOptions { Provider = provider, Issuer = saved.Configuration.Issuer,
                        TunnelResource = saved.Configuration.TunnelResource }.Resource,
                    authorization_servers = new[] { enterprise.Settings.Mode == "entra"
                        ? $"https://login.microsoftonline.com/{enterprise.Settings.TenantId}/v2.0" : saved.Configuration.Issuer },
                    scopes_supported = new[] { enterprise.Settings.Mode == "entra" ? "api://" + enterprise.Settings.ClientId + "/rokorag.search" : "rokorag.search" },
                    bearer_methods_supported = new[] { "header" }
                } });
                if (request.Operation != "token" || enterprise.Settings.Mode != "okta" || (request.Body?.Length ?? 0) > 32768)
                    return Results.Ok(new { status = 400, body = new { error = "unsupported_grant_type" } });
                try
                {
                    var fields = Microsoft.AspNetCore.WebUtilities.QueryHelpers.ParseQuery(request.Body ?? "");
                    if (fields.Any(p => p.Value.Count != 1)) throw new UnauthorizedAccessException();
                    var result = await enterprise.Exchange(fields.ToDictionary(p => p.Key, p => p.Value.ToString()), cancellationToken);
                    return Results.Ok(new { status = 200, body = result });
                }
                catch (UnauthorizedAccessException) { return Results.Ok(new { status = 400, body = new { error = "invalid_grant" } }); }
            }
            if (request.Operation == "resource") return Results.Ok(new { status = 200, body = new
            { resource = saved.Configuration.Issuer.TrimEnd('/') + "/mcp", authorization_servers = new[] { saved.Configuration.Issuer },
                scopes_supported = new[] { ChatAuthentication.Scope }, bearer_methods_supported = new[] { "header" } } });
            string? path = request.Operation switch
            {
                "metadata" => "/.well-known/oauth-authorization-server",
                "token" => "/oauth/token",
                "register" => "/oauth/register",
                "authorize" when provider is "claude" or "direct" || provider == "openai" && saved.Configuration.PublicOAuth => "/oauth/authorize",
                _ => null
            };
            if (path is null || (request.Body?.Length ?? 0) > 32768) return Results.BadRequest();
            using var client = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false })
            { Timeout = TimeSpan.FromSeconds(8) };
            using var message = new HttpRequestMessage(request.Operation is "metadata" or "authorize" ? HttpMethod.Get : HttpMethod.Post,
                $"http://127.0.0.1:{saved.Configuration.Port}{path}" +
                (request.Operation == "authorize" ? "?" + request.Body : ""));
            if (request.Operation is not ("metadata" or "authorize"))
                message.Content = new StringContent(request.Body ?? "", System.Text.Encoding.UTF8,
                    request.Operation == "token" ? "application/x-www-form-urlencoded" : "application/json");
            using var response = await client.SendAsync(message, HttpCompletionOption.ResponseHeadersRead, cancellationToken);
            using var stream = await response.Content.ReadAsStreamAsync(cancellationToken);
            byte[] buffer = new byte[32769];
            int length = 0;
            while (length < buffer.Length)
            {
                int read = await stream.ReadAsync(buffer.AsMemory(length), cancellationToken);
                if (read == 0) break;
                length += read;
            }
            if (length > 32768) return Results.StatusCode(503);
            if (request.Operation == "authorize")
            {
                string? location = response.Headers.Location?.OriginalString;
                if (location is not null && !location.StartsWith("/oauth/authorize?", StringComparison.Ordinal) &&
                    !(Uri.TryCreate(location, UriKind.Absolute, out var callback) &&
                      new ChatAuthenticationOptions { Provider = provider, ApprovedClients = saved.Configuration.ApprovedClients }.AcceptsRedirect(callback.GetLeftPart(UriPartial.Path)) &&
                      callback.Fragment.Length == 0)) return Results.StatusCode(503);
                return Results.Ok(new { status = (int)response.StatusCode,
                    text = System.Text.Encoding.UTF8.GetString(buffer, 0, length),
                    contentType = response.Content.Headers.ContentType?.MediaType ?? "text/plain", location,
                    scriptNonce = response.Headers.TryGetValues("X-RokoRAG-Approval-Nonce", out var nonces) ? nonces.SingleOrDefault() : null });
            }
            if (length == 0 && !response.IsSuccessStatusCode)
                return Results.Ok(new { status = (int)response.StatusCode,
                    retryAfter = response.Headers.RetryAfter?.ToString(),
                    body = new { error = (int)response.StatusCode >= 500 || (int)response.StatusCode == 429
                        ? "temporarily_unavailable" : "invalid_request" } });
            using var document = JsonDocument.Parse(buffer.AsMemory(0, length));
            if (document.RootElement.ValueKind != JsonValueKind.Object) return Results.StatusCode(503);
            var body = System.Text.Json.Nodes.JsonNode.Parse(document.RootElement.GetRawText())!.AsObject();
            if (request.Operation == "metadata" && response.IsSuccessStatusCode)
            {
                // The browser runs on the Native machine; it does not resolve the
                // deployment's token-issuer identifier or Docker service names.
                body["authorization_endpoint"] = provider is "claude" or "direct" || provider == "openai" && saved.Configuration.PublicOAuth
                    ? saved.Configuration.Issuer.TrimEnd('/') + "/oauth/authorize"
                    : $"http://127.0.0.1:{saved.Configuration.Port}/oauth/authorize";
                body["registration_endpoint"] = saved.Configuration.Issuer.TrimEnd('/') + "/oauth/register";
            }
            return Results.Ok(new { status = (int)response.StatusCode, body,
                retryAfter = response.Headers.RetryAfter?.ToString() });
        }
        catch (TaskCanceledException) { return Results.StatusCode(504); }
        catch (Exception error) when (error is HttpRequestException or JsonException)
        { return Results.StatusCode(502); }
        finally { gate.Release(); }
    }

    private async Task StopHost(CancellationToken cancellationToken)
    {
        var previous = host; host = null;
        windowsMcp?.Dispose(); windowsMcp = null;
        var previousWindows = windowsAuthentication; windowsAuthentication = null;
        try
        {
            if (previousWindows is not null) await previousWindows.DisposeAsync();
            if (previous is not null)
            {
                try { await previous.StopAsync(cancellationToken); }
                finally { await previous.DisposeAsync(); }
            }
        }
        finally
        {
            enterprise?.Dispose(); enterprise = null; loadedSharedGeneration = null;
            signing?.Dispose(); signing = null;
            encryption?.Dispose(); encryption = null;
        }
    }

    public async Task StopAsync(CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try { await StopHost(cancellationToken); }
        finally { gate.Release(); }
    }

    public async Task<IResult> Revoke(Guid controller, CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            if (saved is null || !IsControllerActive(controller)) return Results.Unauthorized();
            windowsAuthentication?.Sessions.Revoke();
            windowsMcp?.Revoke();
            if (enterprise?.Enabled == true)
            {
                await File.WriteAllTextAsync(EnterpriseGenerationPath, Guid.NewGuid().ToString("N"), cancellationToken);
                await StopHost(cancellationToken);
                await StartHost(saved.Configuration, cancellationToken);
            }
            if (host is not null) host.Services.GetRequiredService<ChatLocalApproval>().Revoke();
            else
            {
                File.Delete(Path.Combine(directory, "chat-grant.v1"));
                if (provider == "direct") File.Delete(Path.Combine(directory, "chat-grant.v1.connections"));
            }
            return Results.Ok(new { revoked = true });
        }
        finally { gate.Release(); }
    }

    public static void Map(WebApplication app)
    {
        MapProvider(app, "", "openai");
        MapProvider(app, "/claude", "claude");
        MapProvider(app, "/direct", "direct");
    }

    private static void MapProvider(WebApplication app, string suffix, string provider)
    {
        ChatRuntime Runtime(HttpContext context) => provider switch {
            "direct" => context.RequestServices.GetRequiredService<DirectChatRuntime>(),
            "claude" => context.RequestServices.GetRequiredService<ClaudeChatRuntime>(),
            _ => context.RequestServices.GetRequiredService<ChatRuntime>() };
        var api = app.MapGroup("/controller/v1/storage-sources/chat" + suffix);
        api.AddEndpointFilter(async (invocation, next) =>
        {
            var context = invocation.HttpContext;
            context.Response.Headers.CacheControl = "no-store";
            var pairing = context.Items[typeof(NativeTrustAuthority.Peer)] as NativeTrustAuthority.Peer;
            bool query = context.Request.Path.Value!.EndsWith("/authorize") || context.Request.Path.Value.EndsWith("/validate");
            if (!context.Request.IsHttps || pairing is null || pairing.Role != "application")
                return Results.Unauthorized();
            return await next(invocation);
        });
        api.MapPut("/configuration", async (ChatDeployment configuration, HttpContext context) =>
        {
            try
            {
                var result = await Runtime(context).Configure(((NativeTrustAuthority.Peer)context.Items[typeof(NativeTrustAuthority.Peer)]!).ControllerId, configuration, context.RequestAborted);
                context.RequestServices.GetService<RuntimeConfigurationRequest>()?.Applied("chat");
                return Results.Ok(result);
            }
            catch (UnauthorizedAccessException) { return Results.Conflict(new { error = "APPLICATION_PAIRING_INACTIVE" }); }
            catch (Exception error) when (error is ArgumentException or InvalidOperationException)
            { return Results.BadRequest(new { error = "CHAT_CONFIGURATION_INVALID" }); }
            catch (Exception) { return Results.Json(new { error = "CHAT_CONFIGURATION_UNAVAILABLE" }, statusCode: 503); }
        });
        api.MapPost("/revoke", (Delegate)((HttpContext context) =>
            Runtime(context).Revoke(((NativeTrustAuthority.Peer)context.Items[typeof(NativeTrustAuthority.Peer)]!).ControllerId, context.RequestAborted)));
        api.MapPost("/validate", (ChatAuthentication.ChatCheck request, HttpContext context) =>
            Runtime(context).Check(request, null, context.RequestAborted));
        api.MapPost("/identity/status", (Delegate)((HttpContext context) => Runtime(context).EnterpriseConfiguration(
            ((NativeTrustAuthority.Peer)context.Items[typeof(NativeTrustAuthority.Peer)]!).ControllerId, null, context.RequestAborted)));
        api.MapPost("/identity/configure", (EnterpriseChatConfiguration configuration, HttpContext context) => Runtime(context).EnterpriseConfiguration(
            ((NativeTrustAuthority.Peer)context.Items[typeof(NativeTrustAuthority.Peer)]!).ControllerId, configuration, context.RequestAborted));
        api.MapPost("/approve", (ApprovalRequest request, HttpContext context) =>
            Runtime(context).Approve(((NativeTrustAuthority.Peer)context.Items[typeof(NativeTrustAuthority.Peer)]!).ControllerId, request, context.RequestAborted));
        if (provider == "direct") api.MapPost("/connections", (ConnectionRequest request, HttpContext context) =>
            Runtime(context).Connections(((NativeTrustAuthority.Peer)context.Items[typeof(NativeTrustAuthority.Peer)]!).ControllerId, request, context.RequestAborted));
        api.MapPost("/oauth", (OAuthRequest request, HttpContext context) =>
            Runtime(context).OAuth(((NativeTrustAuthority.Peer)context.Items[typeof(NativeTrustAuthority.Peer)]!).ControllerId, request, context.RequestAborted));
        api.MapPost("/authorize", (ChatAuthentication.ChatCheck request, StorageFileAccess files, HttpContext context) =>
            Runtime(context).Check(request, files, context.RequestAborted));
    }
}

[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class ClaudeChatRuntime(string directory, AgentEndpointOptions endpoints, ILogger<ChatRuntime> logger)
    : ChatRuntime(Path.Combine(directory, "claude"), endpoints, logger,
        ChatLocalApproval.PipeName + ".claude", "claude", directory);

[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class DirectChatRuntime(string directory, AgentEndpointOptions endpoints, ILogger<ChatRuntime> logger)
    : ChatRuntime(Path.Combine(directory, "direct"), endpoints, logger,
        ChatLocalApproval.PipeName + ".direct", "direct", directory);
