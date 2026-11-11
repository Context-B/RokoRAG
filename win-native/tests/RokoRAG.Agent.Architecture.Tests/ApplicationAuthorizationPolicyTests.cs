using RokoRAG.Agent.Transport;
namespace RokoRAG.Agent.Architecture.Tests;
public sealed class ApplicationAuthorizationPolicyTests
{
    [Theory]
    [InlineData("/rokorag.native.v1.AgentControl/GetAgentInfo")]
    [InlineData("/rokorag.native.v1.StorageData/WatchFileChanges")]
    [InlineData("/rokorag.native.v1.StorageData/ListDirectory")]
    [InlineData("/rokorag.native.v1.FileAuthorization/AuthorizeChatBatch")]
    [InlineData("/grpc.health.v1.Health/Check")]
    public void OnlyApplicationIdentityCanCallKnownMethods(string method)
    {
        var policy = new ApplicationAuthorizationPolicy();
        Assert.True(policy.IsAllowed("application", method));
        foreach (var role in new string?[] { null, "", "console", "query", "indexer", "tunnel", "unknown" })
            Assert.False(policy.IsAllowed(role, method));
    }
    [Fact]
    public void ApplicationCannotCallUnknownMethods() => Assert.False(new ApplicationAuthorizationPolicy()
        .IsAllowed("application", "/rokorag.native.v1.StorageData/ReadFile"));
}
