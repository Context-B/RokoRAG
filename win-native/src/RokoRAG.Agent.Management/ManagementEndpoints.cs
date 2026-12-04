// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Routing;
using RokoRAG.Agent.Storage;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Net.Http.Headers;

namespace RokoRAG.Agent.Management;

public static class ManagementEndpoints
{
    private const string BasePath = "/management/api/v1/storage-sources";

    public static IEndpointRouteBuilder MapRokoRAGManagementEndpoints(
        this IEndpointRouteBuilder endpoints)
    {
        endpoints.MapGet(
            "/management/health/live",
            () => Results.Ok(new { status = "live" }));

        endpoints.MapGet(
            "/management/deployment/capabilities",
            (IServiceProvider services) => Results.Ok(new
            {
                agent = "rokorag-native-agent",
                release = typeof(ManagementEndpoints).Assembly
                    .GetCustomAttributes(typeof(System.Reflection.AssemblyInformationalVersionAttribute), false)
                    .Cast<System.Reflection.AssemblyInformationalVersionAttribute>()
                    .Single().InformationalVersion,
                protocol_version = 3,
                capabilities = (services.GetService<NativeTrustAuthority>() is not null
                    ? new[] { "pairing-v3" } : Array.Empty<string>()).Concat(
                    services.GetService<IStorageBindingService>() is WindowsStorageBindingService &&
                    services.GetService<CredentialAuthorizationService>() is not null
                        ? new[] { "storage-probe-v1", "credential-authorization-v1" } : Array.Empty<string>()).ToArray()
            }));

        endpoints.MapGet(
            "/management/status",
            () => Results.Ok(new
            {
                status = "scaffold",
                privilegedStorageProvider = "windows-read-only"
            }));

        RouteGroupBuilder storage = endpoints.MapGroup(BasePath);
        storage.AddEndpointFilter(async (context, next) =>
        {
            if (!OperatingSystem.IsWindows()) return Results.Unauthorized();
            LocalStorageAccessService? access = context.HttpContext.RequestServices.GetService<LocalStorageAccessService>();
            if (access is null || !access.Authorizes(context.HttpContext)) return Results.Unauthorized();
            return await next(context);
        });
        MapStorageRoutes(storage);

        // Remote management is restricted to a currently paired controller certificate.
        // Local pipe bearer tokens never grant authority on this listener.
        RouteGroupBuilder controller = endpoints.MapGroup("/controller/v1/storage-sources");
        controller.AddEndpointFilter(async (context, next) =>
        {
            context.HttpContext.Response.Headers.CacheControl = "no-store";
            var peer = context.HttpContext.Items[typeof(NativeTrustAuthority.Peer)] as NativeTrustAuthority.Peer;
            bool read = HttpMethods.IsGet(context.HttpContext.Request.Method) || context.HttpContext.Request.Path.Value!.Contains("/files/") ||
                (HttpMethods.IsPut(context.HttpContext.Request.Method) && context.HttpContext.Request.Path.Value.EndsWith("/configuration"));
            if (peer is null || peer.Role != "application")
                return Results.Unauthorized();
            return await next(context);
        });
        MapStorageRoutes(controller);
        controller.MapPost("/documents/diagnostic-access", CheckDiagnosticAccess);
        controller.MapGet("/{sourceId:guid}/backup-package", async (Guid sourceId, string path,
            string directoryKey, string name, long size, string sha256, string retention, int keep, double reserveGiB,
            double reservePercent, bool rollover, [Microsoft.AspNetCore.Mvc.FromServices] StorageFileAccess access, CancellationToken cancellation) =>
        {
            try { return Results.Ok(new { verified = await access.PublishExportAsync(sourceId, path, directoryKey,
                name, size, sha256, null, cancellation, new(retention, keep, reserveGiB, reservePercent, rollover)) }); }
            catch (ArgumentException) { return Results.BadRequest(); }
            catch (IOException) { return Results.Problem("The saved package could not be verified.", statusCode: 412); }
        });
        controller.MapPut("/{sourceId:guid}/backup-package", async (Guid sourceId, string path,
            string directoryKey, string name, string sha256, string retention, int keep, double reserveGiB,
            double reservePercent, bool rollover, HttpContext context, [Microsoft.AspNetCore.Mvc.FromServices] StorageFileAccess access) =>
        {
            if (context.Request.ContentLength is not long size || size <= 0)
                return Results.BadRequest();
            // Encrypted database packages exceed Kestrel's general request limit. Require an exact length.
            var limit = context.Features.Get<Microsoft.AspNetCore.Http.Features.IHttpMaxRequestBodySizeFeature>();
            if (limit is { IsReadOnly: false }) limit.MaxRequestBodySize = size;
            try
            {
                await access.PublishExportAsync(sourceId, path, directoryKey, name, size, sha256,
                    context.Request.Body, context.RequestAborted, new(retention, keep, reserveGiB, reservePercent, rollover));
                return Results.Ok(new { verified = true });
            }
            catch (ArgumentException) { return Results.BadRequest(); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or System.ComponentModel.Win32Exception)
            { return Results.Problem("Verify the backup destination, write access, checksum and free space.", statusCode: 412); }
        });
        controller.MapPost("/{sourceId:guid}:credential-authorization", async (Guid sourceId,
            IServiceProvider services, CancellationToken cancellationToken) =>
        {
            if (!OperatingSystem.IsWindows()) return Results.NotFound();
            CredentialAuthorizationService? authorization = services.GetService<CredentialAuthorizationService>();
            if (authorization is null) return Results.NotFound();
            return Results.Ok(await authorization.CreateAsync(sourceId, cancellationToken));
        }).RequireRateLimiting("pairing");
        controller.MapGet("/credential-authorizations/{requestId:guid}", (Guid requestId,
            IServiceProvider services) =>
        {
            if (!OperatingSystem.IsWindows()) return Results.NotFound();
            CredentialAuthorizationService? authorization = services.GetService<CredentialAuthorizationService>();
            if (authorization is null) return Results.NotFound();
            return authorization.Find(requestId) is { } value
                ? Results.Ok(value) : Results.NotFound(new { code = "AUTHORIZATION_NOT_FOUND" });
        });
        controller.MapPost("/{sourceId:guid}/files/{operation}", async (Guid sourceId, string operation,
            StorageReadRequest request, [Microsoft.AspNetCore.Mvc.FromServices] StorageFileAccess access,
            [Microsoft.AspNetCore.Mvc.FromServices] ILogger<StorageFileAccess> logger,
            CancellationToken cancellationToken) =>
        {
            try { return Results.Ok(await access.ExecuteAsync(sourceId, operation, request.Path,
                request.Generation, request.Identity, cancellationToken)); }
            catch (ArgumentException) { return Results.BadRequest(new { code = "INVALID_RELATIVE_PATH" }); }
            catch (TimeoutException error)
            {
                logger.LogError(error, "Storage read timed out: source={SourceId} operation={Operation} path={Path}", sourceId, operation, request.Path);
                return Results.Json(new { code = "SOURCE_READ_TIMEOUT" }, statusCode: 503);
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or System.ComponentModel.Win32Exception)
            {
                logger.LogError(error, "Storage read failed: source={SourceId} operation={Operation} path={Path}", sourceId, operation, request.Path);
                return Results.Json(new { code = "SOURCE_READ_UNAVAILABLE" }, statusCode: 412);
            }
        });
        controller.MapGet("/{sourceId:guid}/files/content", async (Guid sourceId, string path,
            HttpContext context, [Microsoft.AspNetCore.Mvc.FromServices] StorageFileAccess access,
            [Microsoft.AspNetCore.Mvc.FromServices] ILogger<StorageFileAccess> logger,
            CancellationToken cancellationToken) =>
        {
            if (!context.Request.Headers.ContainsKey(HeaderNames.IfMatch))
                return Results.Json(new { code = "FILE_IDENTITY_REQUIRED" }, statusCode: 428);
            try
            {
                StorageContent content = await access.OpenContentAsync(sourceId, path, cancellationToken);
                return Results.Stream(content.Stream, "application/octet-stream", lastModified:
                    DateTimeOffset.FromUnixTimeMilliseconds(content.ModifiedNs / 1_000_000),
                    entityTag: new EntityTagHeaderValue($"\"{content.EntityTag}\""), enableRangeProcessing: true);
            }
            catch (ArgumentException) { return Results.BadRequest(new { code = "INVALID_RELATIVE_PATH" }); }
            catch (TimeoutException error)
            {
                logger.LogError(error, "Storage read timed out: source={SourceId} operation={Operation} path={Path}", sourceId, "content", path);
                return Results.Json(new { code = "SOURCE_READ_TIMEOUT" }, statusCode: 503);
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or System.ComponentModel.Win32Exception)
            {
                logger.LogError(error, "Storage read failed: source={SourceId} operation={Operation} path={Path}", sourceId, "content", path);
                return Results.Json(new { code = "SOURCE_READ_UNAVAILABLE" }, statusCode: 412);
            }
        });
        // Retain the Agent's request until RokoRAG has successfully pushed all components.
        controller.MapGet("/recovery", (IServiceProvider services) =>
        {
            var request = services.GetRequiredService<RuntimeConfigurationRequest>();
            var repository = services.GetRequiredService<IStorageSourceRepository>();
            string[] required = request.Required;
            return Results.Ok(new { bootId = request.BootId, configurationRequired = required.Length != 0,
                required, hydrated = repository.IsHydrated });
        });
        controller.MapGet("/configuration", async ([Microsoft.AspNetCore.Mvc.FromServices] IStorageSourceRepository repository, CancellationToken cancellationToken) =>
        {
            var snapshot = await repository.GetSnapshotAsync(cancellationToken);
            return Results.Ok(new { configurationRevision = snapshot.ConfigurationRevision,
                hydrated = repository.IsHydrated, agentInstanceId = snapshot.AgentInstanceId, fileAccessVersion = 3 });
        });
        controller.MapPut("/configuration", (DesiredConfigurationRequest request,
            [Microsoft.AspNetCore.Mvc.FromServices] IStorageSourceManager manager,
            IServiceProvider services, CancellationToken cancellationToken) => ExecuteAsync(async () =>
        {
            if (request.Sources is null)
                throw new StorageSourceValidationException("The desired source list is required.");
            IReadOnlyList<StorageSourceView> sources = await manager.ApplyConfigurationAsync(
                request.ConfigurationRevision,
                request.Sources.Select(source => new DesiredStorageSource(
                    source.SourceId, source.DisplayName, source.Provider, source.LocatorKind,
                    source.ConfiguredPath, source.AuthenticationMode, source.CredentialId,
                    source.Revision, source.DesiredActive)).ToArray(),
                cancellationToken);
            services.GetService<RuntimeConfigurationRequest>()?.Applied("roots");
            return Results.Ok(new
            {
                configurationRevision = request.ConfigurationRevision,
                sources = sources.Select(ToResponse)
            });
        }));
        return endpoints;
    }

    public sealed record DiagnosticFile(Guid SourceId, string Path);
    public sealed record DiagnosticBatch(DiagnosticFile[] Files);

    // Only the paired application calls this endpoint, after checking the indexing-admin session.
    // Opening each source-scoped handle enforces the running service account's Windows file rights.
    private static IResult CheckDiagnosticAccess(DiagnosticBatch batch, HttpContext context,
        [Microsoft.AspNetCore.Mvc.FromServices] IStorageSourceManager manager,
        [Microsoft.AspNetCore.Mvc.FromServices] StorageFileAccess files,
        [Microsoft.AspNetCore.Mvc.FromServices] NativeTrustAuthority trust, CancellationToken ct)
    {
        var peer = context.Items[typeof(NativeTrustAuthority.Peer)] as NativeTrustAuthority.Peer;
        if (!context.Request.IsHttps || peer is null || !trust.IsActive(peer.ControllerId)) return Results.Unauthorized();
        if (!manager.IsHydrated) return Results.StatusCode(503);
        // A search retrieves at most 1,000 candidate documents per authorization pass.
        if (batch.Files is null || batch.Files.Length > 1000) return Results.BadRequest();
        var decisions = new bool[batch.Files.Length];
        for (int i = 0; i < batch.Files.Length; i++)
        {
            ct.ThrowIfCancellationRequested();
            var file = batch.Files[i];
            if (file is null || string.IsNullOrWhiteSpace(file.Path)) return Results.BadRequest();
            try { decisions[i] = files.CanReadAsService(file.SourceId, file.Path); }
            catch (ArgumentException) { return Results.BadRequest(); }
        }
        if (!manager.IsHydrated || !trust.IsActive(peer.ControllerId)) return Results.StatusCode(503);
        return Results.Ok(new { decisions });
    }

    private static void MapStorageRoutes(RouteGroupBuilder storage)
    {
        storage.MapGet("", ListSourcesAsync);
        storage.MapGet("/{sourceId:guid}", GetSourceAsync);
        storage.MapPost("", CreateSourceAsync);
        storage.MapPatch("/{sourceId:guid}", UpdateSourceAsync);
        storage.MapPost("/{sourceId:guid}:probe", ProbeSourceAsync);
        storage.MapPost("/{sourceId:guid}:activate", ActivateSourceAsync);
        storage.MapPost("/{sourceId:guid}:deactivate", DeactivateSourceAsync);
        storage.MapDelete("/{sourceId:guid}", RemoveSourceAsync);
    }

    private static async Task<IResult> ListSourcesAsync(
        bool? includeRemoved,
        IStorageSourceManager manager,
        CancellationToken cancellationToken) =>
        Results.Ok((await manager.ListAsync(includeRemoved ?? false, cancellationToken))
            .Select(ToResponse));

    private static async Task<IResult> GetSourceAsync(
        Guid sourceId,
        IStorageSourceManager manager,
        CancellationToken cancellationToken)
    {
        StorageSourceView? source = await manager.FindAsync(sourceId, cancellationToken);
        return source is null
            ? Results.NotFound(new { code = "SOURCE_NOT_FOUND" })
            : Results.Ok(ToResponse(source));
    }

    private static Task<IResult> CreateSourceAsync(
        CreateSourceRequest request,
        HttpContext context,
        IStorageSourceManager manager,
        CancellationToken cancellationToken) =>
        ExecuteAsync(async () =>
        {
            StorageSourceView created = await manager.CreateAsync(new CreateStorageSource(
                request.DisplayName,
                request.Provider,
                request.LocatorKind,
                request.ConfiguredPath,
                request.AuthenticationMode,
                request.CredentialId,
                request.ExpectedConfigurationRevision), cancellationToken);
            return Results.Created(
                $"{context.Request.Path}/{created.Source.SourceId:D}",
                ToResponse(created));
        });

    private static Task<IResult> UpdateSourceAsync(
        Guid sourceId,
        UpdateSourceRequest request,
        IStorageSourceManager manager,
        CancellationToken cancellationToken) =>
        ExecuteAsync(async () => Results.Ok(ToResponse(await manager.UpdateAsync(
            new UpdateStorageSource(
                sourceId,
                request.ExpectedSourceRevision,
                request.DisplayName,
                request.Provider,
                request.LocatorKind,
                request.ConfiguredPath,
                request.AuthenticationMode,
                request.CredentialId,
                request.ReplaceCredentialId),
            cancellationToken))));

    private static Task<IResult> ProbeSourceAsync(
        Guid sourceId,
        IStorageSourceManager manager,
        CancellationToken cancellationToken) =>
        ExecuteAsync(async () => Results.Ok(ToResponse(
            await manager.ProbeAsync(sourceId, cancellationToken))));

    private static Task<IResult> ActivateSourceAsync(
        Guid sourceId,
        RevisionRequest request,
        IStorageSourceManager manager,
        CancellationToken cancellationToken) =>
        ExecuteAsync(async () => Results.Ok(ToResponse(
            await manager.ActivateAsync(
                sourceId,
                request.ExpectedSourceRevision,
                cancellationToken))));

    private static Task<IResult> DeactivateSourceAsync(
        Guid sourceId,
        RevisionRequest request,
        IStorageSourceManager manager,
        CancellationToken cancellationToken) =>
        ExecuteAsync(async () => Results.Ok(ToResponse(
            await manager.DeactivateAsync(
                sourceId,
                request.ExpectedSourceRevision,
                cancellationToken))));

    private static Task<IResult> RemoveSourceAsync(
        Guid sourceId,
        ulong expectedRevision,
        IStorageSourceManager manager,
        CancellationToken cancellationToken) =>
        ExecuteAsync(async () => Results.Ok(ToResponse(
            await manager.RemoveAsync(sourceId, expectedRevision, cancellationToken))));

    private static async Task<IResult> ExecuteAsync(Func<Task<IResult>> action)
    {
        try
        {
            return await action();
        }
        catch (StorageSourceValidationException error)
        {
            return Results.BadRequest(new
            {
                code = "SOURCE_INVALID",
                message = error.Message,
                errors = error.Errors
            });
        }
        catch (StorageSourceNotFoundException error)
        {
            return Results.NotFound(new
            {
                code = "SOURCE_NOT_FOUND",
                message = error.Message
            });
        }
        catch (StorageSourceConflictException error)
        {
            return Results.Conflict(new
            {
                code = "REVISION_CONFLICT",
                message = error.Message
            });
        }
        catch (StorageSourcePreconditionException error)
        {
            return Results.Json(new
            {
                code = "SOURCE_PRECONDITION_FAILED",
                message = error.Message
            }, statusCode: StatusCodes.Status412PreconditionFailed);
        }
    }

    private static SourceResponse ToResponse(StorageSourceView view) => new(
        view.Source.SourceId,
        view.Source.DisplayName,
        view.Source.Provider,
        view.Source.LocatorKind,
        view.Source.ConfiguredPath,
        view.Source.AuthenticationMode,
        view.Source.CredentialId,
        view.Source.Revision,
        view.Source.Lifecycle,
        view.Status,
        view.Source.ActivationReasonCode);

    private static SourceResponse ToResponse(StorageSource source) => new(
        source.SourceId,
        source.DisplayName,
        source.Provider,
        source.LocatorKind,
        source.ConfiguredPath,
        source.AuthenticationMode,
        source.CredentialId,
        source.Revision,
        source.Lifecycle,
        null);
}

public sealed record CreateSourceRequest(
    string DisplayName,
    StorageProviderKind Provider,
    StorageLocatorKind LocatorKind,
    string ConfiguredPath,
    StorageAuthenticationMode AuthenticationMode,
    Guid? CredentialId,
    ulong ExpectedConfigurationRevision);

public sealed record UpdateSourceRequest(
    ulong ExpectedSourceRevision,
    string? DisplayName = null,
    StorageProviderKind? Provider = null,
    StorageLocatorKind? LocatorKind = null,
    string? ConfiguredPath = null,
    StorageAuthenticationMode? AuthenticationMode = null,
    Guid? CredentialId = null,
    bool ReplaceCredentialId = false);

public sealed record RevisionRequest(ulong ExpectedSourceRevision);
public sealed record StorageReadRequest(string Path, string? Generation = null, string? Identity = null);
public sealed record DesiredConfigurationRequest(ulong ConfigurationRevision, IReadOnlyList<DesiredSourceRequest> Sources);
public sealed record DesiredSourceRequest(Guid SourceId, string DisplayName, StorageProviderKind Provider,
    StorageLocatorKind LocatorKind, string ConfiguredPath, StorageAuthenticationMode AuthenticationMode,
    Guid? CredentialId, ulong Revision, bool DesiredActive);

public sealed record SourceResponse(
    Guid SourceId,
    string DisplayName,
    StorageProviderKind Provider,
    StorageLocatorKind LocatorKind,
    string ConfiguredPath,
    StorageAuthenticationMode AuthenticationMode,
    Guid? CredentialId,
    ulong Revision,
    StorageSourceLifecycle Lifecycle,
    StorageSourceStatus? Status,
    string? ActivationReasonCode = null);
