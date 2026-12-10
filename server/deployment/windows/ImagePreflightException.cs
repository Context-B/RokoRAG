namespace RokoRAG.Deploy;

// Keep the original registry response for diagnostics during installs and updates.
internal sealed class ImagePreflightException : InvalidOperationException
{
    internal ImagePreflightException(string reference, InvalidOperationException cause) : base($"Unable to pull {reference}. {cause.Message}", cause)
        => Reference = reference;
    internal string Reference { get; }

}
