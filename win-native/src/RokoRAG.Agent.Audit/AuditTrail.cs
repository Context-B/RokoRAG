using System.Text.Json;
using System.Text.Json.Serialization;

namespace RokoRAG.Agent.Audit;

public enum AuditAction
{
    CredentialStore = 1001, CredentialResolve = 1002, CredentialStatusFailure = 1003,
    KeyStore = 1011, KeyResolve = 1012, KeyStatusFailure = 1013,
    PairingCode = 2001, Enrollment = 2002, PairingReplacement = 2003,
    ControllerRevocation = 2004, CertificateRenewal = 2010, CertificateRevocation = 2011,
    IssuerRetirement = 2012, IssuerCertificate = 2013, ServingCertificate = 2014, CertificateIssued = 2015,
    IdentityInitialize = 2020, IdentityReset = 2021,
    AuthenticationDenied = 3001, AuthorizationDenied = 3002, LocalAdministration = 3003,
    ApplicationAudit = 4001,
    Started = 9001, Stopped = 9002, RecordingRecovered = 9003, RecordingUnavailable = 9004, Probe = 9005
}

public sealed record AuditUser(string Issuer, string Subject, string Username, string SessionId, string OperationId, string Kind);

public sealed record KeycloakAuditSource(string EventId, DateTimeOffset OccurredAt, string RealmId,
    string RealmName, string EventType, string ActorUserId, string ActorRealmId, string ClientId,
    string ResourceType, string ResourceId, string ActorDisplayName, string ResourceAction = "");

public sealed record AuditActor(string Kind, string? Id = null, string? Certificate = null, AuditUser? User = null, string? WindowsSid = null)
{
    public static readonly AuditActor System = new("system");
    public static readonly AuditActor Unauthenticated = new("unauthenticated");
}

public sealed record AuditEvent(int SchemaVersion, Guid EventUuid, Guid OperationId, DateTimeOffset Timestamp,
    Guid? NativeInstance, AuditAction Action, AuditActor Actor, string? Target, string Outcome, string Reason,
    long Count = 1, DateTimeOffset? FirstOccurrence = null, DateTimeOffset? LastOccurrence = null, string? Origin = null, string? ApplicationAction = null,
    KeycloakAuditSource? Keycloak = null);

public interface IAuditSink { void Write(AuditEvent entry); }

public sealed class AuditUnavailableException(bool mayHaveChanged = false) : Exception(
    mayHaveChanged ? "AUDIT_OUTCOME_UNCONFIRMED: The operation may have completed, but its audit outcome could not be confirmed. Inspect state before retrying."
                   : "AUDIT_UNAVAILABLE: Required Windows audit recording failed; the operation was not authorized to proceed.")
{
    public bool MayHaveChanged { get; } = mayHaveChanged;
}

/// <summary>No queue or persistence: every successful write is confirmed by the Windows sink.</summary>
public sealed class AuditTrail(IAuditSink sink)
{
    public static AuditTrail Unavailable() => new(new MissingSink());
    private sealed class MissingSink : IAuditSink
    { public void Write(AuditEvent entry) => throw new InvalidOperationException("Audit sink not configured."); }
    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web)
    { Converters = { new JsonStringEnumConverter() } };
    private readonly AsyncLocal<AuditActor?> actor = new();
    private readonly object gate = new();
    private string? lastError;
    private DateTimeOffset? unavailableSince;
    private DateTimeOffset? lastSuccess;
    private readonly Dictionary<AuditAction, (DateTimeOffset Window, DateTimeOffset First, DateTimeOffset Last, long Count)> denials = [];
    public Guid? InstanceId { get; set; }
    public AuditActor Actor => actor.Value ?? AuditActor.System;
    public IDisposable As(AuditActor value)
    {
        var previous = actor.Value; actor.Value = value;
        return new RestoreActor(() => actor.Value = previous);
    }
    private sealed class RestoreActor(Action restore) : IDisposable { public void Dispose() => restore(); }

    public object Status(bool probe = true)
    {
        if (probe) TryRecord(AuditAction.Probe, null, "observed", "STATUS_CHECK");
        lock (gate) return new { channel = "RokoRAG/Audit", available = lastError is null && lastSuccess is not null,
            sensitive_operations_blocked = lastError is not null || lastSuccess is null,
            last_error = lastError, last_success = lastSuccess, persistence = "Windows Event Log only" };
    }
    public bool Available { get { lock (gate) return lastError is null && lastSuccess is not null; } }
    public Operation Begin(AuditAction action, string? target = null, bool mutation = true, bool revocation = false)
    {
        var op = new Operation(this, action, target, mutation, revocation, Actor);
        op.Write("attempt", "REQUESTED"); return op;
    }
    public Operation BeginDocument(string target)
    {
        var op = new Operation(this, AuditAction.ApplicationAudit, target, true, false, Actor, "document.read");
        op.Write("attempt", "REQUESTED"); return op;
    }
    public void RecordApplication(Guid eventId, Guid operationId, AuditActor controller, string action,
        string outcome, string reason, string? target, KeycloakAuditSource? keycloak = null) =>
        Write(new(1, eventId, operationId, DateTimeOffset.UtcNow, InstanceId, AuditAction.ApplicationAudit,
            controller, target, outcome, reason, Origin: "docker-application", ApplicationAction: action, Keycloak: keycloak));

    public bool TryRecord(AuditAction action, string? target, string outcome, string reason)
    {
        try { Write(new(1, Guid.NewGuid(), Actor.User is { } user ? Guid.Parse(user.OperationId) : Guid.NewGuid(), DateTimeOffset.UtcNow, InstanceId, action, Actor,
            target, outcome, reason)); return true; }
        catch (AuditUnavailableException) { return false; }
    }
    // Bounded by enum, not attacker-controlled peer/address. Never aggregate secret operations.
    public void Denied(AuditAction action)
    {
        if (action == AuditAction.AuthorizationDenied && Actor.Kind is not ("system" or "unauthenticated"))
        {
            TryRecord(action, null, "denied", "ACCESS_REJECTED");
            return;
        }
        lock (gate)
        {
            var now = DateTimeOffset.UtcNow;
            if (denials.TryGetValue(action, out var prior))
            {
                denials[action] = (prior.Window, prior.Count == 0 ? now : prior.First, now, prior.Count + 1);
                if (now - prior.Window >= TimeSpan.FromSeconds(30)) FlushDenials();
                return;
            }
            denials[action] = (now, now, now, 1);
            FlushDenials();
        }
    }
    public void FlushDenials()
    {
        lock (gate)
            foreach (var (action, value) in denials.ToArray())
                if (value.Count > 0)
                {
                    try
                    {
                        Write(new(1, Guid.NewGuid(), Guid.NewGuid(), DateTimeOffset.UtcNow, InstanceId,
                            action, AuditActor.Unauthenticated, null, "denied", "AGGREGATED_REJECTIONS", value.Count, value.First, value.Last));
                    }
                    catch (AuditUnavailableException) { }
                    // Only aggregation state, never a delivery queue. Outages are reported separately.
                    denials[action] = (DateTimeOffset.UtcNow, value.First, value.Last, 0);
                }
    }
    private void Write(AuditEvent entry)
    {
        lock (gate)
        {
            try
            {
                sink.Write(entry);
                if (lastError is not null)
                {
                    sink.Write(new(1, Guid.NewGuid(), Guid.NewGuid(), DateTimeOffset.UtcNow, InstanceId,
                        AuditAction.RecordingUnavailable, AuditActor.System, null, "observed", "PRIOR_RECORDING_OUTAGE",
                        FirstOccurrence: unavailableSince, LastOccurrence: DateTimeOffset.UtcNow));
                    sink.Write(new(1, Guid.NewGuid(), Guid.NewGuid(), DateTimeOffset.UtcNow, InstanceId,
                        AuditAction.RecordingRecovered, AuditActor.System, null, "observed", "RECORDING_RECOVERED"));
                }
                lastError = null; unavailableSince = null; lastSuccess = DateTimeOffset.UtcNow;
            }
            catch (Exception error)
            {
                // Exception messages can contain request-derived values. Emit only the exception type.
                string safe = "WINDOWS_AUDIT_WRITE_FAILED (" + error.GetType().Name + ")";
                if (lastError != safe) Console.Error.WriteLine(safe + ": sensitive operations require audit recording. Run --audit-status.");
                lastError = safe;
                unavailableSince ??= DateTimeOffset.UtcNow;
                throw new AuditUnavailableException();
            }
        }
    }

    public sealed class Operation(AuditTrail trail, AuditAction action, string? target, bool mutation,
        bool revocation, AuditActor actor, string? applicationAction = null) : IDisposable
    {
        private readonly Guid id = actor.User is { } user ? Guid.Parse(user.OperationId) : Guid.NewGuid();
        private bool finished;
        internal void Write(string outcome, string reason, AuditActor? verifiedActor = null)
        {
            try { trail.Write(new(1, Guid.NewGuid(), id, DateTimeOffset.UtcNow, trail.InstanceId, action,
                verifiedActor ?? actor, target, outcome, reason,
                Origin: applicationAction is null ? null : "native", ApplicationAction: applicationAction)); }
            catch (AuditUnavailableException) when (revocation) { }
        }
        public void Complete(AuditActor? verifiedActor = null)
        {
            finished = true;
            try { Write("succeeded", "COMPLETED", verifiedActor); }
            catch (AuditUnavailableException) { throw new AuditUnavailableException(mutation); }
        }
        public void Dispose()
        {
            if (finished) return;
            finished = true;
            try { Write("failed", "OPERATION_DID_NOT_COMPLETE"); }
            catch (AuditUnavailableException) { throw new AuditUnavailableException(mutation); }
        }
    }
}
