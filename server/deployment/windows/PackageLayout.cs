namespace RokoRAG.Deploy;

internal static class PackageLayout
{
    // Installed launchers and scheduled tasks can run from any working directory.
    public static string? InstalledSource
    {
        get
        {
            var path = Path.Combine(AppContext.BaseDirectory, "payload");
            return File.Exists(Path.Combine(path, ".release-bundle")) ? path : null;
        }
    }

    public static string Python(string source)
    {
        var installed = Path.Combine(source, "python", "python.exe");
        return File.Exists(installed) ? installed : Path.Combine(source, ".venv", "Scripts", "python.exe");
    }
}
