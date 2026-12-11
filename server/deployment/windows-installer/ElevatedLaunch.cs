using System;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Threading;
using System.Runtime.InteropServices;
using System.Security.Principal;
using Microsoft.Win32.SafeHandles;

namespace RokoRAG.Setup;

internal static class ElevatedLaunch
{
    internal static bool IsInteractive(string[] args) =>
        !(args.Length == 1 && args[0] is ("--run-host" or "--run-upgrade-host" or "--start")) &&
        !(args.Length == 2 && args[0] == "--measure-clean-install");

    internal static bool IsAdministrator()
    {
        using var identity = WindowsIdentity.GetCurrent();
        return new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator);
    }

    // Only UI navigation switches may cross from the elevated account. Shell
    // execution verbs, program paths and arbitrary command lines are never inputs.
    internal static string Navigation(string[] args) => string.Join(" ", args.Where(arg => arg is
        "--control" or "--from-control" or "--from-bootstrapper" or "--installer-maintenance" or
        "--review-quick" or "--review-advanced" || PrerequisiteResume(arg)));

    internal static bool PrerequisiteResume(string arg) =>
        arg is "--resume-prerequisites" or "--resume-prerequisites-advanced" or "--resume-prerequisites-restore";

    internal static bool IsSetupRunOnce(string? command, string executable)
    {
        string launcher = "\"" + executable + "\"";
        return string.Equals(command, launcher, StringComparison.OrdinalIgnoreCase) ||
            (command != null && command.StartsWith(launcher + " ", StringComparison.OrdinalIgnoreCase) &&
             PrerequisiteResume(command.Substring(launcher.Length + 1)));
    }

    internal static (string Sid, string Launcher, object Shell) ResolveDesktop()
    {
        // SWC_DESKTOP and SWFO_NEEDDISPATCH select Explorer's desktop even when
        // there are no folder windows. Application belongs to that Explorer instance.
        dynamic windows = Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("9BA05972-F6A8-11CF-A442-00A0C90A8F39"), true)!)!;
        object location = 0, root = 0;
        int hwnd = 0;
        dynamic desktop = windows.FindWindowSW(ref location, ref root, 8, out hwnd, 1);
        if (desktop is null || hwnd == 0 || StandardUser((IntPtr)hwnd) is not string sid)
            throw new InvalidOperationException("Windows could not find a standard Explorer desktop in this session.");
        dynamic shell = desktop.Document.Application;
        return (sid, MaintenanceStop.Launcher, (object)shell);
    }

    internal static string Launch(string[] args, CancellationToken cancellation)
    {
        var desktop = ResolveDesktop();
        return OpenOnDesktop(desktop, desktop.Launcher, Navigation(args), cancellation);
    }

    internal static string LaunchBundle(string source, string arguments, CancellationToken cancellation)
    {
        if (!Path.IsPathRooted(source) || !File.Exists(source))
            throw new FileNotFoundException("Windows could not locate the original setup bundle.");
        return OpenOnDesktop(ResolveDesktop(), source, arguments, cancellation);
    }

    static string OpenOnDesktop((string Sid, string Launcher, object Shell) desktop, string executable,
        string arguments, CancellationToken cancellation)
    {
        if (!File.Exists(executable))
            throw new FileNotFoundException("RokoRAG Setup is not installed for the signed-in desktop user.");
        cancellation.ThrowIfCancellationRequested();
        ((dynamic)desktop.Shell).ShellExecute(executable, arguments, Path.GetDirectoryName(executable), "open", 1);
        return desktop.Sid;
    }

    internal static bool Ready(string sid, bool control)
    {
        // Control may activate an existing Setup window for this same user.
        bool Published(string role)
        {
            var hwnd = SetupWindowSession.FindVisible($"ContextB.RokoRAG.{sid}.{role}");
            return hwnd != IntPtr.Zero && StandardUser(hwnd) == sid;
        }
        return Published("Setup") || (control && Published("Control"));
    }

    static string? StandardUser(IntPtr window)
    {
        GetWindowThreadProcessId(window, out uint pid);
        using var process = OpenProcess(0x1000 /* PROCESS_QUERY_LIMITED_INFORMATION */, false, pid);
        if (process.IsInvalid || !OpenProcessToken(process, 8 /* TOKEN_QUERY */, out var token)) return null;
        using (token)
        {
            if (!GetTokenInformation(token, 20 /* TokenElevation */, out int elevated, sizeof(int), out _))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            if (elevated != 0) return null;
            using var identity = new WindowsIdentity(token.DangerousGetHandle());
            return identity.User?.Value;
        }
    }

    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("kernel32.dll")] static extern SafeProcessHandle OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("advapi32.dll")] static extern bool OpenProcessToken(SafeProcessHandle process, uint access, out SafeAccessTokenHandle token);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool GetTokenInformation(SafeAccessTokenHandle token,
        int informationClass, out int value, int length, out int returned);
}
