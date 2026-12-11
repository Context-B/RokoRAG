using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace RokoRAG.Bootstrap;

// A profile is writable by its owner. Bind elevated removal to the opened
// filesystem object and its resolved path before issuing a delete disposition.
internal static class OwnedRemoval
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern SafeFileHandle CreateFile(string path, uint access, uint sharing, IntPtr security,
        uint creation, uint flags, IntPtr template);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern uint GetFinalPathNameByHandle(SafeFileHandle file, StringBuilder path, uint size, uint flags);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetFileInformationByHandle(SafeFileHandle file, int kind, ref int data, uint size);

    internal static void Delete(string path, bool recursive, string? keepExports = null)
        => Remove(path, recursive, keepExports, false);

    internal static void DeleteEmptyDirectory(string path) => Remove(path, false, null, true);

    static void Remove(string path, bool recursive, string? keepExports, bool emptyDirectory)
    {
        path = Path.GetFullPath(path);
        DeploymentPurge.Check(path);
        // OPEN_REPARSE_POINT and BACKUP_SEMANTICS let us inspect a directory
        // without traversing its final component. Deny rename while it is open.
        using var file = CreateFile(path, 0x10080, 3, IntPtr.Zero, 3, 0x02200000, IntPtr.Zero);
        if (file.IsInvalid)
        {
            int code = Marshal.GetLastWin32Error();
            if (code is 2 or 3) return;
            throw new IOException($"Cannot open {path} for removal.", new Win32Exception(code));
        }
        var resolved = new StringBuilder(32768);
        uint length = GetFinalPathNameByHandle(file, resolved, (uint)resolved.Capacity, 0);
        if (length == 0 || length >= resolved.Capacity ||
            !resolved.ToString().Equals(@"\\?\" + path, StringComparison.OrdinalIgnoreCase))
            throw new IOException("Cannot verify uninstall target " + path);
        var attributes = File.GetAttributes(path);
        if ((attributes & FileAttributes.ReparsePoint) != 0) throw new IOException("Linked uninstall target: " + path);
        if (emptyDirectory)
        {
            if ((attributes & FileAttributes.Directory) == 0) throw new IOException("Expected a directory at " + path);
            if (Directory.GetFileSystemEntries(path).Length != 0) return;
        }
        else if ((attributes & FileAttributes.Directory) != 0)
        {
            if (!recursive) throw new IOException("Expected a disk file at " + path);
            foreach (string child in Directory.GetFileSystemEntries(path))
            {
                if (string.Equals(path, keepExports, StringComparison.OrdinalIgnoreCase) &&
                    child.EndsWith(".age", StringComparison.OrdinalIgnoreCase) && File.Exists(child)) continue;
                Delete(child, true, keepExports);
            }
            if (keepExports != null && Directory.Exists(keepExports) &&
                (keepExports + "\\").StartsWith(path + "\\", StringComparison.OrdinalIgnoreCase) &&
                Directory.GetFileSystemEntries(path).Length != 0) return;
        }
        // FileDispositionInfoEx: delete on close, including read-only packaged assets.
        int disposition = 1 | 16;
        if (!SetFileInformationByHandle(file, 21, ref disposition, sizeof(int)))
            throw new IOException("Cannot remove " + path, new Win32Exception(Marshal.GetLastWin32Error()));
    }
}
