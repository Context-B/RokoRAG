namespace RokoRAG.Deploy;

// The update has not reached its transaction when an image pull fails.
// Keep the pull error for diagnostics and give Setup a short, actionable message.
internal sealed class ImagePreflightException : InvalidOperationException
{
    internal ImagePreflightException(string reference, InvalidOperationException cause) : base(MessageFor(reference, cause.Message), cause) { }

    static string MessageFor(string reference, string error)
    {
        var first = reference.Split('/')[0];
        string registry = reference.Contains('/') && (first.Contains('.') || first.Contains(':') || first == "localhost") ? first : "docker.io";
        string[] connectionErrors = ["no route to host", "connection refused", "network is unreachable", "i/o timeout", "no such host", "context deadline exceeded"];
        return connectionErrors.Any(text => error.Contains(text, StringComparison.OrdinalIgnoreCase))
            ? $"The WSL deployment could not reach {registry}. Make the registry reachable, then retry the update."
            : $"Setup could not prepare an application image from {registry}. Check the saved diagnostics, then retry the update.";
    }
}
