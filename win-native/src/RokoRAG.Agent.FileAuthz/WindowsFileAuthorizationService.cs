// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.ComponentModel;
using Microsoft.Extensions.Logging;

namespace RokoRAG.Agent.FileAuthz;

public sealed class WindowsFileAuthorizationService : IFileAuthorizationService, IDisposable
{
    private const uint FileGenericRead = 0x0001 | 0x0008 | 0x0080 | 0x00020000 | 0x00100000;
    private readonly SafeAuthzResourceManager resourceManager;
    private readonly ILogger<WindowsFileAuthorizationService> logger;
    private readonly int maxConcurrency;

    public WindowsFileAuthorizationService(ILogger<WindowsFileAuthorizationService> logger)
        : this(logger, new FileAuthorizationOptions()) { }

    public WindowsFileAuthorizationService(
        ILogger<WindowsFileAuthorizationService> logger,
        FileAuthorizationOptions options)
    {
        if (!OperatingSystem.IsWindows())
            throw new PlatformNotSupportedException("Windows file authorization requires Windows.");
        this.logger = logger;
        maxConcurrency = Math.Max(1, options.MaxConcurrency);
        resourceManager = WindowsAuthz.InitializeResourceManager();
    }

    public ValueTask<IReadOnlyList<FileAuthorizationDecision>> AuthorizeAsync(
        string userSid,
        IReadOnlyList<FileAuthorizationRequest> requests,
        CancellationToken cancellationToken)
    {
        if (string.IsNullOrWhiteSpace(userSid)) throw new ArgumentException("A Windows SID is required.");
        try { using SafeAuthzClientContext _ = WindowsAuthz.InitializeContextFromSid(resourceManager, userSid); }
        catch (Win32Exception error) { throw new ArgumentException("The Windows SID is invalid.", nameof(userSid), error); }
        return AuthorizeCoreAsync(() => WindowsAuthz.InitializeContextFromSid(resourceManager, userSid), requests, cancellationToken);
    }

    /// <summary>Preserve groups and restrictions from a verified Windows logon token.</summary>
    public ValueTask<IReadOnlyList<FileAuthorizationDecision>> AuthorizeAsync(
        Microsoft.Win32.SafeHandles.SafeAccessTokenHandle token,
        IReadOnlyList<FileAuthorizationRequest> requests, CancellationToken cancellationToken) =>
        AuthorizeCoreAsync(() => WindowsAuthz.InitializeContextFromToken(resourceManager, token), requests, cancellationToken);

    private async ValueTask<IReadOnlyList<FileAuthorizationDecision>> AuthorizeCoreAsync(
        Func<SafeAuthzClientContext> createContext, IReadOnlyList<FileAuthorizationRequest> requests,
        CancellationToken cancellationToken)
    {
        if (requests.Count is 0 or > FileAuthorizationOptions.MaximumBatchSize)
            throw new ArgumentException($"Between 1 and {FileAuthorizationOptions.MaximumBatchSize} files are required.");

        FileAuthorizationRequest[] normalized = requests.Select(request =>
        {
            if (!string.Equals(request.RequestedAccess, "read", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("Only read authorization is supported.");
            if (string.IsNullOrWhiteSpace(request.Path)) throw new ArgumentException("A file path is required.");
            string path = Path.GetFullPath(request.Path);
            if (!Path.IsPathFullyQualified(path)) throw new ArgumentException("File paths must be fully qualified.");
            return request with { Path = path, RequestedAccess = "read" };
        }).ToArray();

        FileAuthorizationDecision?[] decisions = new FileAuthorizationDecision?[normalized.Length];
        int workerCount = Math.Min(maxConcurrency, normalized.Length);
        int chunkSize = (int)Math.Ceiling((double)normalized.Length / workerCount);
        Task[] workers = Enumerable.Range(0, workerCount).Select(index => Task.Run(() =>
        {
            using SafeAuthzClientContext context = createContext();
            int end = Math.Min(normalized.Length, (index + 1) * chunkSize);
            for (int item = index * chunkSize; item < end; item++)
            {
                cancellationToken.ThrowIfCancellationRequested();
                decisions[item] = Check(context, normalized[item].Path);
            }
        }, cancellationToken)).ToArray();
        await Task.WhenAll(workers);
        return decisions.Select(decision => decision ?? throw new InvalidOperationException(
            "A file authorization decision was not produced.")).ToArray();
    }

    private FileAuthorizationDecision Check(SafeAuthzClientContext context, string path)
    {
        IntPtr descriptor = IntPtr.Zero;
        DateTimeOffset observedAt = DateTimeOffset.UtcNow;
        try
        {
            uint descriptorError = WindowsAuthz.ReadSecurityDescriptor(path, out descriptor);
            if (descriptorError != 0)
            {
                string reason = descriptorError is 2 or 3 ? "PATH_NOT_FOUND" : "SECURITY_DESCRIPTOR_UNAVAILABLE";
                logger.LogWarning("File authorization could not read security descriptor path={Path} error={Error}",
                    path, descriptorError);
                return new(FileAuthorizationResult.Indeterminate, reason, observedAt);
            }

            bool allowed = WindowsAuthz.CheckAccess(context, descriptor, FileGenericRead,
                out uint granted, out uint accessError);
            if (accessError == 5)
            {
                logger.LogDebug("Windows Authz denied read path={Path} granted={Granted:X8}", path, granted);
                return new(FileAuthorizationResult.Deny, "READ_DENIED", observedAt);
            }
            if (accessError != 0)
            {
                logger.LogWarning("Windows Authz returned an error path={Path} error={Error}", path, accessError);
                return new(FileAuthorizationResult.Indeterminate, "AUTHZ_ACCESS_CHECK_FAILED", observedAt);
            }
            logger.LogDebug("Windows Authz read decision path={Path} allowed={Allowed} granted={Granted:X8}",
                path, allowed, granted);
            return allowed
                ? new(FileAuthorizationResult.Allow, "READ_ALLOWED", observedAt)
                : new(FileAuthorizationResult.Deny, "READ_DENIED", observedAt);
        }
        catch (Exception error) when (error is Win32Exception or UnauthorizedAccessException or IOException)
        {
            logger.LogWarning(error, "Windows Authz evaluation failed path={Path}", path);
            return new(FileAuthorizationResult.Indeterminate, "AUTHZ_EVALUATION_FAILED", observedAt);
        }
        finally { WindowsAuthz.FreeSecurityDescriptor(descriptor); }
    }

    public void Dispose() => resourceManager.Dispose();
}
