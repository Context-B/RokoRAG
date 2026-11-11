// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Security.Claims;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using Microsoft.AspNetCore.Authentication;
using Microsoft.AspNetCore;
using Microsoft.EntityFrameworkCore;
using OpenIddict.Abstractions;
using OpenIddict.Server.AspNetCore;
using OpenIddict.Validation.AspNetCore;
using static OpenIddict.Abstractions.OpenIddictConstants;

namespace RokoRAG.Agent.Host;

public sealed class ChatTokenDatabase(DbContextOptions<ChatTokenDatabase> options) : DbContext(options);

[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public static class ChatAuthentication
{
    public const string LocalClientId = "rokorag-api-test";
    public const string LocalRedirect = "http://127.0.0.1:8467/callback";
    public const string Scope = "rokorag.search";
    public const string ClientId = "rokorag-chatgpt";
    private const string ServerScheme = OpenIddictServerAspNetCoreDefaults.AuthenticationScheme;
    private const string ValidationScheme = OpenIddictValidationAspNetCoreDefaults.AuthenticationScheme;

    public static void Configure(WebApplicationBuilder builder, ChatAuthenticationOptions options,
        string directory, X509Certificate2 signingCertificate, string? ownerSid, string? ownerFile = null,
        string approvalPipeName = ChatLocalApproval.PipeName, X509Certificate2? encryptionCertificate = null)
    {
        builder.Logging.AddFilter("OpenIddict", LogLevel.Warning);
        builder.Logging.AddFilter("Microsoft.AspNetCore.Hosting.Diagnostics", LogLevel.Warning);
        builder.Services.AddSingleton(options);
        string grantKey = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(
            "personal-login-v2\n" + options.Issuer + "\n" + string.Join("\n", options.Resources))));
        builder.Services.AddSingleton(new ChatLocalApproval(ownerSid, ownerFile, approvalPipeName,
            Path.Combine(directory, "chat-grant.v1"), grantKey, perConnection: options.Provider == "direct"));
        builder.Services.AddHostedService(s => s.GetRequiredService<ChatLocalApproval>());
        builder.Services.AddDbContext<ChatTokenDatabase>(o =>
        {
            o.UseSqlite("Data Source=" + Path.Combine(directory, "chat-tokens.db"));
            o.UseOpenIddict();
        });
        builder.Services.AddAuthentication();
        builder.Services.AddOpenIddict()
            .AddCore(o => o.UseEntityFrameworkCore().UseDbContext<ChatTokenDatabase>())
            .AddServer(o =>
            {
                o.SetIssuer(new Uri(options.Issuer));
                o.SetAuthorizationEndpointUris("/oauth/authorize").SetTokenEndpointUris("/oauth/token");
                o.AllowAuthorizationCodeFlow().AllowRefreshTokenFlow().RequireProofKeyForCodeExchange();
                o.RegisterScopes(Scope);
                o.RegisterResources(options.Resources);
                o.SetAccessTokenLifetime(TimeSpan.FromHours(1));
                o.SetAuthorizationCodeLifetime(TimeSpan.FromMinutes(1));
                // Durable Native consent is the revocation boundary. Refresh tokens
                // rotate but do not expire merely because time or a restart passed.
                o.SetRefreshTokenLifetime(null);
                o.AddSigningCertificate(signingCertificate);
                if (encryptionCertificate is not null) o.AddEncryptionCertificate(encryptionCertificate);
                else o.AddEncryptionKey(new Microsoft.IdentityModel.Tokens.RsaSecurityKey(
                    signingCertificate.GetRSAPrivateKey() ?? throw new InvalidOperationException("Missing OAuth encryption key.")));
                o.DisableAccessTokenEncryption();
                o.UseAspNetCore().EnableAuthorizationEndpointPassthrough().EnableTokenEndpointPassthrough();
            })
            .AddValidation(o =>
            {
                o.UseLocalServer();
                o.AddAudiences(options.Resources);
                o.EnableTokenEntryValidation();
                o.UseAspNetCore();
            });
    }

    public static async Task InitializeAsync(WebApplication app, ChatAuthenticationOptions options)
    {
        using var scope = app.Services.CreateScope();
        await scope.ServiceProvider.GetRequiredService<ChatTokenDatabase>().Database.EnsureCreatedAsync();
        var manager = scope.ServiceProvider.GetRequiredService<IOpenIddictApplicationManager>();
        var descriptor = new OpenIddictApplicationDescriptor
        {
            ClientId = LocalClientId, ClientType = ClientTypes.Public,
            DisplayName = "RokoRAG local API test", ConsentType = ConsentTypes.Explicit,
            RedirectUris = { new Uri(LocalRedirect) },
            Permissions =
            {
                Permissions.Endpoints.Authorization, Permissions.Endpoints.Token,
                Permissions.GrantTypes.AuthorizationCode, Permissions.GrantTypes.RefreshToken,
                Permissions.ResponseTypes.Code, Permissions.Prefixes.Scope + Scope, Permissions.Prefixes.Resource + options.Resource
            },
            Requirements = { Requirements.Features.ProofKeyForCodeExchange }
        };
        foreach (var resource in options.Resources) descriptor.Permissions.Add(Permissions.Prefixes.Resource + resource);
        var existing = await manager.FindByClientIdAsync(LocalClientId);
        if (existing is null) await manager.CreateAsync(descriptor);
        else await manager.UpdateAsync(existing, descriptor);
        existing = await manager.FindByClientIdAsync(ClientId);
        if (options.RedirectUri.Length == 0)
        {
            if (existing is not null) await manager.DeleteAsync(existing);
        }
        else
        {
            descriptor.ClientId = ClientId;
            descriptor.DisplayName = "RokoRAG ChatGPT";
            descriptor.RedirectUris.Clear();
            descriptor.RedirectUris.Add(new Uri(options.RedirectUri));
            if (existing is null) await manager.CreateAsync(descriptor);
            else await manager.UpdateAsync(existing, descriptor);
        }

        // Existing DCR registrations must follow the deployment's exact audience
        // binding, including removal of an old tunnel on reconfiguration.
        await foreach (var application in manager.ListAsync())
        {
            string? id = await manager.GetClientIdAsync(application);
            if (options.Provider == "direct" && !options.AcceptsClient(id))
            { await manager.DeleteAsync(application); continue; }
            if (id?.StartsWith(options.ClientPrefix, StringComparison.Ordinal) != true) continue;
            var registered = new OpenIddictApplicationDescriptor();
            await manager.PopulateAsync(registered, application);
            registered.Permissions.RemoveWhere(p => p.StartsWith(Permissions.Prefixes.Resource, StringComparison.Ordinal));
            foreach (var resource in options.Resources) registered.Permissions.Add(Permissions.Prefixes.Resource + resource);
            await manager.UpdateAsync(application, registered);
        }
        if (options.Provider == "direct")
        {
            var approvals = app.Services.GetRequiredService<ChatLocalApproval>();
            foreach (var grant in approvals.Connections())
                if (!options.AcceptsClient(grant.ClientId)) approvals.RevokeConnection(grant.Id);
        }
    }

    public static void Map(WebApplication app, ChatAuthenticationOptions options)
    {
        app.MapPost("/oauth/register", async (HttpContext context, IOpenIddictApplicationManager manager) =>
        {
            context.Response.Headers.CacheControl = "no-store";
            if (context.Request.ContentType?.Split(';')[0] != "application/json") return Results.BadRequest();
            context.Features.Get<Microsoft.AspNetCore.Http.Features.IHttpMaxRequestBodySizeFeature>()!.MaxRequestBodySize = 32768;
            System.Text.Json.JsonDocument document;
            try { document = await System.Text.Json.JsonDocument.ParseAsync(context.Request.Body, cancellationToken: context.RequestAborted); }
            catch (System.Text.Json.JsonException) { return Results.BadRequest(new { error = "invalid_client_metadata" }); }
            using (document)
            {
                var metadata = document.RootElement;
                if (metadata.ValueKind != System.Text.Json.JsonValueKind.Object ||
                    !metadata.TryGetProperty("redirect_uris", out var redirects) || redirects.ValueKind != System.Text.Json.JsonValueKind.Array ||
                    redirects.GetArrayLength() != 1 || redirects[0].ValueKind != System.Text.Json.JsonValueKind.String ||
                    !options.AcceptsRedirect(redirects[0].GetString()) ||
                    (metadata.TryGetProperty("token_endpoint_auth_method", out var method) && method.GetRawText() != "\"none\""))
                    return Results.BadRequest(new { error = "invalid_client_metadata" });
                if (await manager.CountAsync(context.RequestAborted) >= 128)
                    return Results.Json(new { error = "temporarily_unavailable" }, statusCode: 429);
                string clientId = (options.Provider == "direct" ? DirectChatClients.Prefix(options.ApprovedClient(redirects[0].GetString())!) : options.ClientPrefix) + Guid.NewGuid().ToString("N");
                string redirect = redirects[0].GetString()!;
                var registered = new OpenIddictApplicationDescriptor
                {
                    ClientId = clientId, ClientType = ClientTypes.Public, DisplayName = options.DisplayName + " connection",
                    ConsentType = ConsentTypes.Explicit, RedirectUris = { new Uri(redirect) },
                    Permissions = { Permissions.Endpoints.Authorization, Permissions.Endpoints.Token,
                        Permissions.GrantTypes.AuthorizationCode, Permissions.GrantTypes.RefreshToken,
                        Permissions.ResponseTypes.Code, Permissions.Prefixes.Scope + Scope,
                        Permissions.Prefixes.Resource + options.Resource },
                    Requirements = { Requirements.Features.ProofKeyForCodeExchange }
                };
                foreach (var resource in options.Resources) registered.Permissions.Add(Permissions.Prefixes.Resource + resource);
                await manager.CreateAsync(registered, context.RequestAborted);
                return Results.Json(new { client_id = clientId, redirect_uris = new[] { redirect },
                    token_endpoint_auth_method = "none", grant_types = new[] { "authorization_code", "refresh_token" },
                    response_types = new[] { "code" }, scope = Scope + " offline_access" }, statusCode: 201);
            }
        }).RequireRateLimiting("chat");
        // The SDK challenge uses the canonical resource origin for metadata.
        app.MapGet("/.well-known/oauth-protected-resource/mcp", () => Results.Ok(new
        {
            resource = options.Resource, authorization_servers = new[] { options.Issuer.TrimEnd('/') + "/" },
            scopes_supported = new[] { Scope }, bearer_methods_supported = new[] { "header" }
        }));
        app.MapGet("/oauth/authorize", (HttpContext context, ChatLocalApproval approvals) =>
        {
            context.Response.Headers.CacheControl = "no-store";
            context.Response.Headers["Referrer-Policy"] = "no-referrer";
            context.Response.Headers.ContentSecurityPolicy = "default-src 'none'; form-action 'self'; frame-ancestors 'none'";
            var request = context.GetOpenIddictServerRequest()!;
            if (!options.AcceptsClient(request.ClientId)) return Results.BadRequest(new { error = Errors.InvalidClient });
            if (options.Provider == "direct" && !options.AcceptsRedirect(request.RedirectUri))
                return Results.BadRequest(new { error = Errors.InvalidRequest });
            // OpenIddict has already validated the registered client and exact callback.
            if (request.GetScopes().Any(s => s != Scope && s != Scopes.OfflineAccess) ||
                !request.HasScope(Scope) || request.CodeChallengeMethod != CodeChallengeMethods.Sha256 ||
                request.GetResources().Any(r => !options.Resources.Contains(r, StringComparer.Ordinal)))
                return Results.BadRequest(new { error = Errors.InvalidRequest });
            string serialized = string.Join("&", context.Request.Query.Where(p => p.Key != "approval")
                .OrderBy(p => p.Key, StringComparer.Ordinal).Select(p => Uri.EscapeDataString(p.Key) + "=" + Uri.EscapeDataString(p.Value.ToString())));
            string digest = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(serialized)));
            string code = context.Request.Query["approval"].ToString();
            if (code.Length == 0)
            {
                try { code = approvals.Begin(digest, request.ClientId,
                    options.Provider == "direct" ? options.ApprovedClient(request.RedirectUri)!.Name : options.DisplayName); }
                catch (InvalidOperationException) { return Results.StatusCode(429); }
                return Results.Redirect("/oauth/authorize?" + serialized + "&approval=" + code);
            }
            if (code.Length != 32 || !code.All(Uri.IsHexDigit)) return Results.BadRequest();
            string? subject = approvals.Consume(code, digest);
            if (subject is null)
            {
                return ChatApprovalPage.Render(context, code, options.Provider, options.DisplayName);
            }
            var identity = new ClaimsIdentity(ServerScheme);
            identity.SetClaim(Claims.Subject, subject);
            if (options.Provider == "direct") identity.SetClaim("rokorag_client", request.ClientId);
            var principal = new ClaimsPrincipal(identity);
            principal.SetScopes(request.GetScopes());
            principal.SetResources(request.GetResources().DefaultIfEmpty(options.Resource));
            principal.SetDestinations(_ => [Destinations.AccessToken]);
            return Results.SignIn(principal, authenticationScheme: ServerScheme);
        }).RequireRateLimiting("chat");

        app.MapPost("/oauth/token", async (HttpContext context, ChatLocalApproval approvals) =>
        {
            var result = await context.AuthenticateAsync(ServerScheme);
            if (result.Principal is null || !options.AcceptsClient(result.Principal.GetClaim("rokorag_client")) || !approvals.IsActive(result.Principal.GetClaim(Claims.Subject), result.Principal.GetClaim("rokorag_client")))
                return Results.Forbid(new AuthenticationProperties(new Dictionary<string, string?>
                { [OpenIddictServerAspNetCoreConstants.Properties.Error] = Errors.InvalidGrant }), [ServerScheme]);
            // The authenticated authorization-code/refresh-token principal carries
            // the input token's creation and expiration dates. Those dates validate
            // the input token; they must not become the lifetime of newly issued
            // access and refresh tokens. Let OpenIddict apply the configured lifetime
            // for each output token instead.
            result.Principal.SetCreationDate(null).SetExpirationDate(null);
            return Results.SignIn(result.Principal, authenticationScheme: ServerScheme);
        }).RequireRateLimiting("chat");

    }

    public sealed record ChatFile(string SourceId, string Path, string Identity);
    public static bool IsChatGptRedirect(string? value) =>
        Uri.TryCreate(value, UriKind.Absolute, out var uri) && uri.Scheme == "https" &&
        uri.Host == "chatgpt.com" && uri.IsDefaultPort && uri.UserInfo.Length == 0 &&
        uri.Query.Length == 0 && uri.Fragment.Length == 0 &&
        (uri.AbsolutePath == "/connector_platform_oauth_redirect" ||
         System.Text.RegularExpressions.Regex.IsMatch(uri.AbsolutePath, @"^/connector/oauth/[A-Za-z0-9_-]+$"));
    public sealed record ChatCheck(string Token, ChatFile[]? Files = null, bool DocumentAuthorizationStub = false,
        bool IncludeWindowsIdentity = false);
}
