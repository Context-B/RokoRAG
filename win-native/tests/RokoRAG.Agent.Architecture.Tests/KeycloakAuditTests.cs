using System.Reflection;
using System.Text.Json;
using RokoRAG.Agent.Audit;
using RokoRAG.Agent.Transport;
using RokoRAG.Native.V1;
using Grpc.Core;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class KeycloakAuditTests
{
    // Source time identity and readable explanation survive recording.
    [Theory]
    [InlineData("LOGIN", "succeeded", "successful sign-in")]
    [InlineData("LOGIN_ERROR", "failed", "does not establish the identity")]
    [InlineData("UPDATE_CREDENTIAL", "succeeded", "sign-in credentials")]
    public void SourceTimeIdentityAndReadableExplanationSurviveRecording(string type, string outcome, string explanation)
    {
        var sink = new TestAudit();
        var trail = new AuditTrail(sink);
        var sourceTime = DateTimeOffset.UtcNow.AddDays(-3);
        var source = new RokoRAG.Agent.Audit.KeycloakAuditSource(Guid.NewGuid().ToString("D"), sourceTime,
            Guid.NewGuid().ToString("D"), "rokorag", type, "account-id", "account-realm", "console", "", "", "Test User");
        trail.RecordApplication(Guid.NewGuid(), Guid.NewGuid(), new AuditActor("controller", "controller-id"),
            "keycloak.user", outcome, "KEYCLOAK_REPORTED", null, source);
        var entry = Assert.Single(sink.Entries);
        Assert.Equal(sourceTime, entry.Keycloak!.OccurredAt);
        Assert.True(entry.Timestamp > entry.Keycloak.OccurredAt);
        var formatter = typeof(AuditTrail).Assembly.GetType("RokoRAG.Agent.Audit.AuditMessage")!;
        var description = (string)formatter.GetMethod("Format", BindingFlags.Public | BindingFlags.Static)!.Invoke(null, [entry])!;
        Assert.Contains(explanation, description);
        Assert.Contains(source.EventId, description);
        Assert.Contains("Test User", description);
        Assert.Contains("Original event time", description);
        var json = JsonSerializer.Serialize(entry, AuditTrail.Json);
        Assert.Contains("\"keycloak\"", json);
        Assert.Contains("controller-id", json);
    }

    // Grpc acknowledges source only after recording and rejects invalid source.
    [Fact]
    public async Task GrpcAcknowledgesSourceOnlyAfterRecordingAndRejectsInvalidSource()
    {
        var sink = new TestAudit();
        var service = new AuditGrpcService(new AuditTrail(sink));
        var context = new Context();
        var http = new Microsoft.AspNetCore.Http.DefaultHttpContext();
        http.Items[typeof(AuditActor)] = new AuditActor("controller", "application");
        context.UserState["__HttpContext"] = http;
        var request = new SubmitAuditRequest { EventUuid = Guid.NewGuid().ToString("D"),
            OperationUuid = Guid.NewGuid().ToString("D"), Action = "keycloak.admin", Outcome = "succeeded",
            Reason = "KEYCLOAK_REPORTED", Keycloak = new() { EventId = Guid.NewGuid().ToString("D"),
                OccurredUnixMs = DateTimeOffset.UtcNow.AddHours(-1).ToUnixTimeMilliseconds(),
                RealmId = "realm", RealmName = "master", EventType = "CREATE", ResourceType = "CLIENT" } };
        var response = await service.Submit(request, context);
        Assert.Equal(request.Keycloak.EventId, response.SourceEventId);
        Assert.Equal(request.Keycloak.EventId, Assert.Single(sink.Entries).Keycloak!.EventId);
        sink.Fail = true;
        Assert.Equal(StatusCode.Unavailable, (await Assert.ThrowsAsync<RpcException>(() => service.Submit(request, context))).StatusCode);
        request.Keycloak.ActorDisplayName = "injected\nline";
        Assert.Equal(StatusCode.InvalidArgument, (await Assert.ThrowsAsync<RpcException>(() => service.Submit(request, context))).StatusCode);
    }

    private sealed class Context : ServerCallContext
    {
        protected override string MethodCore => "/rokorag.native.v1.Audit/Submit";
        protected override string HostCore => "localhost";
        protected override string PeerCore => "fixture";
        protected override DateTime DeadlineCore => DateTime.MaxValue;
        protected override Metadata RequestHeadersCore => new();
        protected override CancellationToken CancellationTokenCore => CancellationToken.None;
        protected override Metadata ResponseTrailersCore => new();
        protected override Status StatusCore { get; set; }
        protected override WriteOptions? WriteOptionsCore { get; set; }
        protected override AuthContext AuthContextCore => null!;
        protected override ContextPropagationToken CreatePropagationTokenCore(ContextPropagationOptions? options) => throw new NotSupportedException();
        protected override Task WriteResponseHeadersAsyncCore(Metadata headers) => Task.CompletedTask;
    }
}
