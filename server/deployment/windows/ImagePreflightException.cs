namespace RokoRAG.Deploy;

// Keep the original registry response for diagnostics during installs and updates.
internal sealed class ImagePreflightException : InvalidOperationException
{
    internal ImagePreflightException(string reference, InvalidOperationException cause) : base(MessageFor(reference, cause.Message), cause)
        => Reference = reference;
    internal string Reference { get; }

    static string MessageFor(string reference, string error)
    {
        var first = reference.Split('/')[0];
        string registry = reference.Contains('/') && (first.Contains('.') || first.Contains(':') || first == "localhost") ? first : "docker.io";
        string[] connectionErrors = ["no route to host", "connection refused", "network is unreachable", "i/o timeout", "no such host", "context deadline exceeded"];
        if (connectionErrors.Any(text => error.Contains(text, StringComparison.OrdinalIgnoreCase)))
        {
            if (registry.StartsWith("host.wslc.internal:", StringComparison.OrdinalIgnoreCase))
                return $"WSL could not reach {registry} on this Windows machine. For a separate VM, build with an image registry reachable from the VM.";
            return $"WSL could not reach {registry}. Check the registry address and connectivity before retrying.";
        }
        return $"Setup could not pull an application image from {registry}. Save diagnostics for the registry response.";
    }
}
