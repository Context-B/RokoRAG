namespace RokoRAG.Agent.Transport;

public sealed class ApplicationAuthorizationPolicy
{
    private static readonly HashSet<string> Methods = new(StringComparer.Ordinal)
    {
        "/rokorag.native.v1.Audit/Submit",
        "/rokorag.native.v1.EncryptionKey/StoreOnce",
        "/rokorag.native.v1.EncryptionKey/Status",
        "/rokorag.native.v1.EncryptionKey/Resolve",
        "/rokorag.native.v1.ProviderCredential/Store",
        "/rokorag.native.v1.ProviderCredential/Status",
        "/rokorag.native.v1.ProviderCredential/Resolve",
        "/rokorag.native.v1.AgentControl/GetAgentInfo",
        "/rokorag.native.v1.AgentControl/ListSources",
        "/rokorag.native.v1.StorageData/WatchFileChanges",
        "/rokorag.native.v1.StorageData/ListDirectory",
        "/rokorag.native.v1.StorageData/ScanFiles",
        "/rokorag.native.v1.FileAuthorization/AuthorizeChatBatch",
        "/rokorag.native.v1.FileAuthorization/ReadSourceDocument",
        "/grpc.health.v1.Health/Check",
        "/grpc.health.v1.Health/Watch",
    };
    public bool IsAllowed(string? role, string method) =>
        role == "application" && Methods.Contains(method);
}
