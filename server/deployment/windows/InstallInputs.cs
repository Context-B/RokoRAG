namespace RokoRAG.Deploy;

internal sealed record MigrationConflict(string? Saved, string Incoming, string Volume, string? InstallationId, string? VolumeCreated);

internal sealed class DatabaseIdentityFailure() : Exception("Cannot verify ownership or creation identity of the saved PostgreSQL volume. Check the deployment profile and original WSL storage before retrying.");

internal sealed class MigrationReviewRequired(MigrationConflict conflict)
    : InvalidOperationException("The saved database migration differs from the incoming release. A verified recovery copy is required before migration.")
{
    internal MigrationConflict Conflict => conflict;
}

// Supplied by the interactive installer through a private pipe. Never persisted by the host.
internal sealed class InstallInputs
{
    public bool RestoringBackup { get; set; }
    public string? PairingCode { get; set; }
    public string? Username { get; set; }
    public string? InstanceName { get; set; }
    public string? Email { get; set; }
    public string? Password { get; set; }
    public MigrationConflict? ReviewedMigration { get; set; }

    public void ClearPairing() => PairingCode = null;
    public void ClearPassword() => Password = null;
}
