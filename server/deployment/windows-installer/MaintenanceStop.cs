using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Security.Principal;
using System.Threading;

namespace RokoRAG.Setup;

// Shared by Burn and the wizard. The marker bridges the package replacement
// and the upgrade journal while preventing automatic sign-in startup.
internal static class MaintenanceStop
{
    internal static readonly string Vendor = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "RokoRAG");
    internal static readonly string Root = Path.Combine(Vendor, "setup");
    internal static readonly string Launcher = Path.Combine(Vendor, "Programs", "RokoRAG.Setup.exe");
    internal static string EventName
    {
        get { using var current = WindowsIdentity.GetCurrent(); return $@"Local\RokoRAG.{current.User!.Value}.setup-Wsl-owner"; }
    }
    static string RecordPath => Path.Combine(Root, "installer-stop");
    internal static bool Pending => File.Exists(RecordPath);

    [DataContract]
    internal sealed class Release
    {
        [DataMember] public string Id = "";
        [DataMember] public string Version = "";
    }

    internal static Release? ActiveRelease()
    {
        var path = Path.Combine(Root, "active-release.json");
        if (!File.Exists(path)) return null;
        using var stream = File.OpenRead(path);
        var release = (Release?)new DataContractJsonSerializer(typeof(Release)).ReadObject(stream);
        return release != null && System.Text.RegularExpressions.Regex.IsMatch(release.Id, @"\A[0-9A-F]{64}-[0-9.]{3,20}\z")
            && Version.TryParse(release.Version, out _) && release.Id.EndsWith("-" + release.Version, StringComparison.Ordinal)
            ? release : throw new InvalidDataException("The active RokoRAG release record is invalid.");
    }

    internal static FileStream StartLock() => new(Path.Combine(Root, "start.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
    internal static FileStream UpdateLock() => new(Path.Combine(Root, "update.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);

    internal static bool OperationInProgress()
    {
        try { using var probe = new FileStream(Path.Combine(Root, "update.lock"), FileMode.Open, FileAccess.ReadWrite, FileShare.None); return false; }
        catch (FileNotFoundException) { return false; }
        catch (DirectoryNotFoundException) { return false; }
        catch (IOException error) when ((error.HResult & 0xffff) is 32 or 33) { return true; }
    }

    internal static bool Matches(string releaseId) => Pending && string.Equals(File.ReadAllText(RecordPath), releaseId, StringComparison.Ordinal);

    // The caller owns start.lock so even launchers from older packages cannot
    // start a host between the stop decision and the durable marker.
    internal static void Record(string releaseId)
    {
        if (Pending) throw new InvalidOperationException("Reopen RokoRAG Setup to finish or cancel the previous maintenance operation.");
        var temporary = RecordPath + "." + Guid.NewGuid().ToString("N");
        try
        {
            using (var file = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                var bytes = System.Text.Encoding.ASCII.GetBytes(releaseId);
                file.Write(bytes, 0, bytes.Length);
                file.Flush(true);
            }
            File.Move(temporary, RecordPath);
        }
        finally { File.Delete(temporary); }
    }

    internal static void Clear() => File.Delete(RecordPath);

    internal static bool Running()
    {
        if (!EventWaitHandle.TryOpenExisting(EventName, out var handle)) return false;
        handle.Dispose();
        return true;
    }

    internal static void Stop() => Stop(false);

    internal static void Stop(bool uninstall)
    {
        if (EventWaitHandle.TryOpenExisting(EventName, out var handle))
            using (handle) handle.Set();
        // PostgreSQL may need several minutes to drain and release its VHDX.
        var timeout = Stopwatch.StartNew();
        while (Running() && timeout.Elapsed < TimeSpan.FromMinutes(5)) Thread.Sleep(250);
        if (Running()) throw new TimeoutException("RokoRAG is still stopping. Retry setup after it stops.");

        var wslc = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "WSL", "wslc.exe");
        if (uninstall && !File.Exists(wslc)) return;
        using var sessions = Process.Start(new ProcessStartInfo(wslc, "system session list")
        { UseShellExecute = false, RedirectStandardOutput = true, CreateNoWindow = true })!;
        var output = sessions.StandardOutput.ReadToEndAsync();
        if (!sessions.WaitForExit(15000) || sessions.ExitCode != 0)
            throw new IOException("Setup could not verify that the RokoRAG WSL session stopped.");
        if (System.Text.RegularExpressions.Regex.IsMatch(output.GetAwaiter().GetResult(), @"(?m)^[ \t]*\d+[ \t]+\d+[ \t]+rokorag[ \t\r]*$"))
        {
            if (!uninstall) throw new IOException("The RokoRAG WSL session is still active. Setup cannot continue until the session stops.");
            using var stop = Process.Start(new ProcessStartInfo(wslc, "--session rokorag system session terminate")
                { UseShellExecute = false, CreateNoWindow = true })!;
            if (!stop.WaitForExit(15000) || stop.ExitCode != 0)
                throw new IOException("Could not terminate the RokoRAG WSLC session.");
        }
    }

    // Restore through the staged launcher's normal start path, including its
    // release checks and runtime lock. This also works after an MSI rollback.
    internal static void Restore()
    {
        if (!Pending) return;
        var release = ActiveRelease();
        if (release == null || !Matches(release.Id))
            throw new InvalidOperationException("The interrupted installer stop does not match the active RokoRAG release.");
        var executable = Path.Combine(Root, "releases", release.Id, "RokoRAG.Setup.exe");
        if (!File.Exists(executable)) throw new FileNotFoundException("The previous signed RokoRAG launcher is missing.");
        if (Running()) throw new IOException("The previous shutdown is still in progress. Retry recovery when RokoRAG has stopped.");
        using (StartLock()) Clear();
        try
        {
            using var process = Process.Start(new ProcessStartInfo(executable, "--start")
            { UseShellExecute = false, CreateNoWindow = true })!;
            // The launcher queues the host and exits. Verify the host picked
            // up the launch so a failed start cannot silently clear recovery.
            var timeout = Stopwatch.StartNew();
            if (!process.WaitForExit(15000)) throw new IOException("The previous RokoRAG launcher did not respond.");
            while (!Running() && timeout.Elapsed < TimeSpan.FromSeconds(20)) Thread.Sleep(250);
            if (!Running())
                throw new IOException("The previous RokoRAG release could not be restarted. Open RokoRAG Control to retry.");
        }
        catch
        {
            using var startup = StartLock();
            Record(release.Id);
            throw;
        }
    }
}
