using System.Text.Json;
using RokoRAG.Agent.Credentials;

namespace RokoRAG.Agent.Architecture.Tests;

public class EncryptionKeyInventoryTests
{
    // Inventory contains recovery identifiers and timestamp only.
    [Fact]
    public void InventoryContainsRecoveryIdentifiersAndTimestampOnly()
    {
        if (!OperatingSystem.IsWindows()) return;
        Guid installation = Guid.NewGuid();
        var written = DateTimeOffset.UtcNow;
        var item = WindowsCredentialBroker.DescribeEncryptionKey(
            $"RokoRAG/EncryptionKey/{installation:D}/database-tde-keyring", written.ToFileTime());
        Assert.NotNull(item);
        Assert.Equal(installation, item.InstallationId);
        Assert.Equal("database-tde-keyring", item.Purpose);
        Assert.Equal(written.ToFileTime(), item.LastWritten.ToFileTime());
        using var json = JsonDocument.Parse(JsonSerializer.Serialize(item));
        Assert.Equal(3, json.RootElement.EnumerateObject().Count());
    }

    // Inventory excludes unrelated or malformed credentials.
    [Theory]
    [InlineData("RokoRAG/Storage/05231597-cd81-4aae-b0cb-97e19fe7207b/password")]
    [InlineData("RokoRAG/EncryptionKey/not-a-uuid/database-tde-keyring")]
    [InlineData("RokoRAG/EncryptionKey/05231597-cd81-4aae-b0cb-97e19fe7207b/unknown")]
    public void InventoryExcludesUnrelatedOrMalformedCredentials(string target)
    {
        if (!OperatingSystem.IsWindows()) return;
        Assert.Null(WindowsCredentialBroker.DescribeEncryptionKey(target, 0));
    }
}
