using System;
using System.IO;

namespace RokoRAG.Bootstrap;

// Runs from the downloaded bundle, including when the installed launcher or WSLC is missing.
internal static class DeploymentPurge
{
    static FileAttributes? Attributes(string path)
    {
        try { return File.GetAttributes(path); }
        catch (FileNotFoundException) { return null; }
        catch (DirectoryNotFoundException) { return null; }
    }

    internal static void Check(string path)
    {
        for (string? part = Path.GetFullPath(path); part != null; part = Path.GetDirectoryName(part))
            if ((Attributes(part).GetValueOrDefault() & FileAttributes.ReparsePoint) != 0)
                throw new IOException("Linked uninstall target: " + part);
    }

    internal static void RemoveSelectedExport(string file)
    {
        // Only encrypted backup packages explicitly chosen in the file picker are external purge targets.
        Check(file);
        if (!file.EndsWith(".tar.age", StringComparison.OrdinalIgnoreCase))
            throw new IOException("Expected an exported RokoRAG backup: " + file);
        if (Attributes(file) != null) File.Delete(file);
    }
}
