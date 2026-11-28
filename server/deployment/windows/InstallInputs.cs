namespace RokoRAG.Deploy;

// Supplied by the interactive installer through a private pipe. Never persisted by the host.
internal sealed class InstallInputs
{
    public string? PairingCode { get; set; }
    public string? Username { get; set; }
    public string? Email { get; set; }
    public string? Password { get; set; }

    public void ClearPairing() => PairingCode = null;
    public void ClearPassword() => Password = null;
}
