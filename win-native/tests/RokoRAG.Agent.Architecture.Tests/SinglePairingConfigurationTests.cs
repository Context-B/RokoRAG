using System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Host;
using RokoRAG.Agent.Management;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class SinglePairingConfigurationTests
{
    // Replacement preserves configuration and delayed old disconnect does not
    // disconnect new session.
    [Fact]
    public async Task ReplacementPreservesConfigurationAndDelayedOldDisconnectDoesNotDisconnectNewSession()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-pairing-config-" + Guid.NewGuid().ToString("N"));
        Guid active = Guid.NewGuid();
        var runtime = new ChatRuntime(directory, new AgentEndpointOptions(), NullLogger<ChatRuntime>.Instance)
        { IsControllerActive = id => id == active };
        try
        {
            var desired = new ChatDeployment("disabled", IdentityMode: "native_single_user");
            Guid old = active;
            await runtime.Configure(active, desired, default);
            var files = Directory.GetFiles(directory);
            var configuration = files.Single(p => File.ReadAllText(p).Contains("Configuration"));
            string before = File.ReadAllText(configuration);
            Assert.DoesNotContain(old.ToString(), before);
            active = Guid.NewGuid();
            await runtime.Configure(active, desired, default);
            Assert.Equal(before, File.ReadAllText(configuration));
            await runtime.Disconnect(old);
            await runtime.StopAsync(default);
            await runtime.StartAsync(default);
            await runtime.Configure(active, desired, default);
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => OperatingSystem.IsWindows() ? runtime.Configure(old, desired, default) : throw new PlatformNotSupportedException());
        }
        finally
        {
            await runtime.StopAsync(default);
            if (Directory.Exists(directory)) Directory.Delete(directory, true);
        }
    }
}

