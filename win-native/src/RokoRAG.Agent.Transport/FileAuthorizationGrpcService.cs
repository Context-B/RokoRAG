// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Google.Protobuf.WellKnownTypes;
using Grpc.Core;
using RokoRAG.Agent.Audit;
using RokoRAG.Agent.FileAuthz;
using RokoRAG.Agent.Storage;
using RokoRAG.Native.V1;

namespace RokoRAG.Agent.Transport;

public sealed class FileAuthorizationGrpcService(
    IFileAuthorizationService authorization,
    IStorageSourceCatalog sources,
    IChatIdentityResolver identity, StorageFileAccess files, AuditTrail? audit = null) : FileAuthorization.FileAuthorizationBase
{
    private readonly AuditTrail audit = audit ?? AuditTrail.Unavailable();
    public override async Task ReadSourceDocument(ReadSourceDocumentRequest request,
        IServerStreamWriter<SourceDocumentChunk> output, ServerCallContext context)
    {
        try
        {
            string sid = await identity.ResolveSidAsync("documents", request.AccessToken, context.CancellationToken)
                ?? throw new RpcException(new Status(StatusCode.Unauthenticated, "Browser sign-in required."));
            if (!sources.IsHydrated)
                throw new RpcException(new Status(StatusCode.Unavailable, "Native storage configuration unavailable."));
            if (!Guid.TryParse(request.Path?.SourceId, out Guid source))
                throw new ArgumentException();
            var controller = context.GetHttpContext().Items[typeof(AuditActor)] as AuditActor ?? AuditActor.Unauthenticated;
            using var attribution = audit.As(controller with { WindowsSid = sid });
            using var operation = audit.BeginDocument(source.ToString("D") + ":" + StorageFileAccess.Normalize(request.Path.Value));
            var content = await files.OpenContentAsync(source, request.Path.Value, context.CancellationToken,
                async (path, ct) => {
                    var decisions = await authorization.AuthorizeAsync(sid, [new(path, "read")], ct);
                    if (decisions.Count != 1 || decisions[0].Result != FileAuthorizationResult.Allow)
                    {
                        audit.Denied(AuditAction.AuthorizationDenied);
                        throw new UnauthorizedAccessException();
                    }
                });
            await using var stream = content.Stream;
            if (await identity.ResolveSidAsync("documents", request.AccessToken, context.CancellationToken) != sid)
                throw new RpcException(new Status(StatusCode.Unauthenticated, "Browser sign-in required."));
            string etag = "\"" + content.EntityTag + "\"";
            string range = request.IfRange.Length != 0 && request.IfRange != etag ? "" : request.Range;
            (long offset, long length, bool partial) parsed;
            try { parsed = SourceRange.Parse(range, content.Size); }
            catch (SourceRangeException) {
                throw new RpcException(new Status(StatusCode.OutOfRange, "Invalid byte range."),
                    new Metadata { { "source-size", content.Size.ToString(System.Globalization.CultureInfo.InvariantCulture) } });
            }
            var (offset, length, partial) = parsed;
            await output.WriteAsync(new SourceDocumentChunk { Size = (ulong)content.Size,
                Offset = (ulong)offset, Length = (ulong)length, Partial = partial, Etag = etag }, context.CancellationToken);
            if (request.MetadataOnly) { operation.Complete(); return; }
            stream.Seek(offset, SeekOrigin.Begin);
            byte[] buffer = new byte[65536];
            while (length > 0)
            {
                int read = await stream.ReadAsync(buffer.AsMemory(0, (int)Math.Min(length, buffer.Length)), context.CancellationToken);
                if (read == 0) throw new IOException();
                await output.WriteAsync(new SourceDocumentChunk { Data = Google.Protobuf.ByteString.CopyFrom(buffer, 0, read) }, context.CancellationToken);
                length -= read;
            }
            operation.Complete();
        }
        catch (AuditUnavailableException error) { throw new RpcException(new Status(StatusCode.Unavailable, error.Message)); }
        catch (RpcException error) when (error.StatusCode == StatusCode.Unauthenticated)
        { audit.Denied(AuditAction.AuthenticationDenied); throw; }
        catch (RpcException) { throw; }
        catch (ArgumentException) { throw new RpcException(new Status(StatusCode.InvalidArgument, "Invalid source request.")); }
        catch (SourceRangeException) { throw new RpcException(new Status(StatusCode.OutOfRange, "Invalid byte range.")); }
        catch (UnauthorizedAccessException) { throw new RpcException(new Status(StatusCode.NotFound, "Document unavailable.")); }
        catch (IOException) { throw new RpcException(new Status(StatusCode.NotFound, "Document unavailable.")); }
        catch (TimeoutException) { throw new RpcException(new Status(StatusCode.Unavailable, "Source unavailable.")); }
    }

    public override async Task<AuthorizeBatchResponse> AuthorizeChatBatch(
        AuthorizeChatBatchRequest request,
        ServerCallContext context)
    {
        try
        {
            string sid = await identity.ResolveSidAsync(request.Provider, request.AccessToken, context.CancellationToken)
                ?? throw new RpcException(new Status(StatusCode.Unauthenticated, "Chat authentication required."));
            if (!sources.IsHydrated)
                throw new RpcException(new Status(StatusCode.FailedPrecondition,
                    "Native storage configuration is not available."));
            if (request.Items.Count is 0 or > FileAuthorizationOptions.MaximumBatchSize)
                throw new ArgumentException($"Between 1 and {FileAuthorizationOptions.MaximumBatchSize} files are required.");
            if (request.Items.Any(item => string.IsNullOrWhiteSpace(item.ItemId)) ||
                request.Items.Select(item => item.ItemId).Distinct(StringComparer.Ordinal).Count() != request.Items.Count)
                throw new ArgumentException("Each file requires a unique item ID.");

            var resolved = new List<FileAuthorizationRequest>(request.Items.Count);
            foreach (AuthorizationItem item in request.Items)
            {
                if (!Guid.TryParse(item.Path?.SourceId, out Guid sourceId))
                    throw new ArgumentException("Each file requires a valid source UUID.");
                StorageSourceView? view = await sources.FindAsync(sourceId, context.CancellationToken);
                if (view?.Source.Lifecycle != StorageSourceLifecycle.Active)
                    throw new RpcException(new Status(StatusCode.FailedPrecondition,
                        "Every file must belong to an active source."));
                string relative = StorageFileAccess.Normalize(item.Path.Value);
                string fullPath = relative == "."
                    ? Path.GetFullPath(view.Source.ConfiguredPath)
                    : Path.GetFullPath(Path.Combine(view.Source.ConfiguredPath,
                        relative.Replace('/', Path.DirectorySeparatorChar)));
                string root = Path.GetFullPath(view.Source.ConfiguredPath).TrimEnd(
                    Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                if (!fullPath.Equals(root, StringComparison.OrdinalIgnoreCase) &&
                    !fullPath.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                    throw new ArgumentException("A file path resolves outside its source.");
                resolved.Add(new(fullPath, item.RequestedAccess));
            }

            IReadOnlyList<FileAuthorizationDecision> decisions =
                await identity.AuthorizeWindowsAsync(request.Provider, request.AccessToken, resolved, context.CancellationToken)
                ?? await authorization.AuthorizeAsync(sid, resolved, context.CancellationToken);
            if (await identity.ResolveSidAsync(request.Provider, request.AccessToken, context.CancellationToken) != sid)
                throw new RpcException(new Status(StatusCode.Unauthenticated, "Chat authentication changed."));
            if (decisions.Count != request.Items.Count)
                throw new InvalidOperationException("File authorization returned an invalid decision count.");

            AuthorizeBatchResponse response = new();
            for (int index = 0; index < decisions.Count; index++)
            {
                FileAuthorizationDecision decision = decisions[index];
                response.Decisions.Add(new AuthorizationDecision
                {
                    ItemId = request.Items[index].ItemId,
                    Result = decision.Result switch
                    {
                        FileAuthorizationResult.Allow => AuthorizationResult.Allow,
                        FileAuthorizationResult.Deny => AuthorizationResult.Deny,
                        _ => AuthorizationResult.Indeterminate
                    },
                    Reason = decision.Reason,
                    ObservedAt = Timestamp.FromDateTimeOffset(decision.ObservedAt)
                });
            }
            return response;
        }
        catch (RpcException) { throw; }
        catch (ArgumentException error)
        {
            throw new RpcException(new Status(StatusCode.InvalidArgument, error.Message));
        }
        catch (PlatformNotSupportedException)
        {
            throw new RpcException(new Status(StatusCode.FailedPrecondition,
                "Windows file authorization is unavailable."));
        }
        catch (UnauthorizedAccessException)
        { throw new RpcException(new Status(StatusCode.Unauthenticated, "Windows session expired or revoked.")); }
    }
}
