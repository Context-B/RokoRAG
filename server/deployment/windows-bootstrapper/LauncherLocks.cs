using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Microsoft.Win32.SafeHandles;
using RokoRAG.Setup;

namespace RokoRAG.Bootstrap;

// Restart Manager discovers the processes with the actual file open, including
// windows in disconnected sessions. Only our installed launcher may be killed.
internal static class LauncherLocks
{
    [StructLayout(LayoutKind.Sequential)]
    internal struct Identity
    {
        internal int Pid;
        internal System.Runtime.InteropServices.ComTypes.FILETIME Created;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct ResourceUser
    {
        internal Identity Process;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] internal string Name;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)] internal string Service;
        internal uint Type, Status, Session;
        [MarshalAs(UnmanagedType.Bool)] internal bool Restartable;
    }

    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)] static extern int RmStartSession(out uint session, int flags, StringBuilder key);
    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)] static extern int RmRegisterResources(uint session, uint files, string[] paths, uint apps, IntPtr app, uint services, IntPtr service);
    [DllImport("rstrtmgr.dll")] static extern int RmGetList(uint session, out uint needed, ref uint count, [In, Out] ResourceUser[]? users, out uint reasons);
    [DllImport("rstrtmgr.dll")] static extern int RmEndSession(uint session);
    [DllImport("kernel32.dll", SetLastError = true)] static extern SafeProcessHandle OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool GetProcessTimes(SafeProcessHandle handle, out System.Runtime.InteropServices.ComTypes.FILETIME creation, out long exit, out long kernel, out long user);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool QueryFullProcessImageName(SafeProcessHandle handle, uint flags, StringBuilder path, ref int length);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool TerminateProcess(SafeProcessHandle handle, uint code);
    [DllImport("kernel32.dll", SetLastError = true)] static extern uint WaitForSingleObject(SafeProcessHandle handle, uint milliseconds);

    const int MoreData = 234;
    const uint Query = 0x1000, Synchronize = 0x100000, Terminate = 1;

    [DllImport("advapi32.dll", SetLastError = true)]
    static extern bool OpenProcessToken(SafeProcessHandle process, uint access, out SafeAccessTokenHandle token);

    // UAC can substitute another administrator's token. Resolve the original
    // account from the still-running bundle rather than its command line.
    internal static string InitiatingAccount(int requester)
    {
        using var process = OpenProcess(Query, false, requester);
        if (process.IsInvalid || !ImagePath(process).Equals(System.Windows.Forms.Application.ExecutablePath, StringComparison.OrdinalIgnoreCase))
            throw new UnauthorizedAccessException("Cannot verify the initiating installer.");
        const uint tokenQuery = 8;
        if (!OpenProcessToken(process, tokenQuery, out var token)) throw new Win32Exception(Marshal.GetLastWin32Error());
        using (token)
        using (var identity = new System.Security.Principal.WindowsIdentity(token.DangerousGetHandle()))
            return identity.User!.Value;
    }

    internal static Identity[] Find(string launcher)
    {
        var directory = Path.GetDirectoryName(launcher)!;
        var paths = new[] { launcher, Path.ChangeExtension(launcher, ".dll") }.Where(File.Exists).ToArray();
        if (paths.Length == 0) return Array.Empty<Identity>();
        Check(RmStartSession(out uint session, 0, new StringBuilder(33))); // Windows session keys are 32 characters plus NUL.
        try
        {
            Check(RmRegisterResources(session, (uint)paths.Length, paths, 0, IntPtr.Zero, 0, IntPtr.Zero));
            uint count = 0;
            ResourceUser[]? buffer = null;
            // The list can grow between sizing and reading if more users open Setup.
            for (int attempt = 0; attempt < 4; attempt++)
            {
                int error = RmGetList(session, out uint needed, ref count, buffer, out _);
                if (error == 0) return buffer?.Take((int)count).Select(user => user.Process).ToArray() ?? Array.Empty<Identity>();
                if (error != MoreData) Check(error);
                buffer = new ResourceUser[count = needed];
            }
            throw new IOException($"Windows could not settle the list of processes using {directory}.");
        }
        finally { RmEndSession(session); }
    }

    static void Check(int error)
    {
        if (error != 0) throw new Win32Exception(error);
    }

    static bool Matches(SafeProcessHandle handle, Identity process, string path) =>
        !handle.IsInvalid && GetProcessTimes(handle, out var created, out _, out _, out _) &&
        created.dwHighDateTime == process.Created.dwHighDateTime && created.dwLowDateTime == process.Created.dwLowDateTime &&
        ImagePath(handle).Equals(path, StringComparison.OrdinalIgnoreCase);

    static string ImagePath(SafeProcessHandle handle)
    {
        var path = new StringBuilder(32768); // Extended Windows paths can exceed MAX_PATH.
        int size = path.Capacity;
        return QueryFullProcessImageName(handle, 0, path, ref size) ? path.ToString() : "";
    }

    internal static Identity[] CloseNormally(string launcher)
    {
        var blockers = Find(launcher);
        foreach (var identity in blockers)
        {
            using var handle = OpenProcess(Query | Synchronize, false, identity.Pid);
            if (!Matches(handle, identity, launcher)) continue;
            try { using var process = Process.GetProcessById(identity.Pid); process.CloseMainWindow(); }
            catch (ArgumentException) { } // The window already exited.
            catch (InvalidOperationException) { }
        }
        if (blockers.Length == 0) return blockers;
        // A normal WPF close should finish promptly. A modal dialog can prevent Close.
        var elapsed = Stopwatch.StartNew();
        do
        {
            Thread.Sleep(250);
            blockers = Find(launcher);
        } while (blockers.Length != 0 && elapsed.Elapsed < TimeSpan.FromSeconds(5));
        return blockers;
    }

    internal static void Force(string launcher)
    {
        foreach (var process in Find(launcher))
        {
            using var handle = OpenProcess(Query | Synchronize | Terminate, false, process.Pid);
            if (!Matches(handle, process, launcher)) continue;
            if (TerminateProcess(handle, 1)) WaitForSingleObject(handle, 5000);
        }
    }

    internal static int ElevatedForce(int requester)
    {
        using var process = OpenProcess(Query | Synchronize, false, requester);
        if (process.IsInvalid || !ImagePath(process).Equals(System.Windows.Forms.Application.ExecutablePath, StringComparison.OrdinalIgnoreCase))
            return 5;
        Force(MaintenanceStop.Launcher);
        return Find(MaintenanceStop.Launcher).Length == 0 ? 0 : 5;
    }
}
