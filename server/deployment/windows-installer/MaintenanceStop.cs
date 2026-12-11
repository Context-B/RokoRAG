using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Security.Principal;
using System.Threading;
using System.Text.RegularExpressions;

namespace RokoRAG.Setup;

// Shared by Burn and the wizard. The marker bridges the package replacement
// and the upgrade journal while preventing automatic sign-in startup.
internal static class MaintenanceStop
{
    internal static readonly string Vendor = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "RokoRAG");
    internal static readonly string Root = Path.Combine(Vendor, "setup");
    internal static readonly string Launcher = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "RokoRAG", "Programs", "RokoRAG.Setup.exe");
    internal static string? DeploymentSid => Microsoft.Win32.Registry.GetValue(
        @"HKEY_LOCAL_MACHINE\SOFTWARE\Context B\RokoRAG\Installer", "AccountSid", null) as string;
    internal static bool Removing => Microsoft.Win32.Registry.GetValue(
        @"HKEY_LOCAL_MACHINE\SOFTWARE\Context B\RokoRAG\DeploymentRemoval", "Removing", null) is 1;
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

    // Both sides hold this only for a synchronous stage transition or stop decision.
    // The kernel releases ownership if either process exits during the transition.
    internal static IDisposable StageLock()
    {
        var mutex = new Mutex(false, EventName + ".stage");
        try { mutex.WaitOne(); }
        catch (AbandonedMutexException) { }
        return new StageLease(mutex);
    }

    sealed class StageLease(Mutex mutex) : IDisposable
    {
        public void Dispose() { mutex.ReleaseMutex(); mutex.Dispose(); }
    }

    [DataContract]
    internal sealed class WorkerStatus
    {
        [DataMember] public int? WorkerPid { get; set; }
        [DataMember] public string? Stage { get; set; }
        [DataMember] public string? Activity { get; set; }
        public DateTime ObservedUtc { get; set; }
    }

    internal static WorkerStatus ReadWorkerStatus()
    {
        try
        {
            string path = Path.Combine(Root, "status.json");
            // Take the timestamp first so replacement can only underestimate freshness.
            var observed = File.GetLastWriteTimeUtc(path);
            using var stream = new FileStream(path, FileMode.Open,
                FileAccess.Read, FileShare.Read | FileShare.Delete);
            var status = (WorkerStatus?)new DataContractJsonSerializer(typeof(WorkerStatus)).ReadObject(stream) ?? new WorkerStatus();
            status.ObservedUtc = observed;
            return status;
        }
        catch (Exception ex) when (ex is IOException or SerializationException) { return new WorkerStatus(); }
    }

    internal static Process? ObserveWorker(WorkerStatus status)
    {
        if (status.WorkerPid is int pid) return OpenReleaseHost(pid);
        // Earlier releases publish their stage without a PID. WSLC reports the
        // session creator; verify its staged executable before identifying it.
        if (!File.Exists(Wslc)) return null;
        var session = FindSession(Wslc);
        return session.Success ? OpenReleaseHost(int.Parse(session.Groups["pid"].Value)) : null;
    }

    internal static bool CanStopWorker(Process? worker, WorkerStatus status)
    {
        if (worker == null || worker.HasExited || status.ObservedUtc < worker.StartTime.ToUniversalTime()) return false;
        if (status.WorkerPid == worker.Id) return status.Stage is "images" or "ready";
        // Legacy hosts do not synchronize the transition from images to migration.
        // Ready is terminal until shutdown. Reject a snapshot from a previous host.
        return status.WorkerPid == null && status.Stage == "ready";
    }

    static string Wslc => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "WSL", "wslc.exe");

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

    internal static bool StopRequested()
    {
        if (!EventWaitHandle.TryOpenExisting(EventName, out var handle)) return false;
        using (handle) return handle.WaitOne(0);
    }

    // Caller holds start.lock throughout confirmation. Pin the owner event
    // before checking the process so a late click cannot signal its successor.
    internal static bool TryStopObserved(Process worker, Action beforeSignal)
    {
        using var stage = StageLock();
        if (!EventWaitHandle.TryOpenExisting(EventName, out var handle)) return false;
        using (handle) return SignalIfSafe(worker, ReadWorkerStatus(), handle, beforeSignal);
    }

    internal static bool SignalIfSafe(Process worker, WorkerStatus current, EventWaitHandle ownerEvent, Action beforeSignal)
    {
        if (!CanStopWorker(worker, current) || ownerEvent.WaitOne(0)) return false;
        beforeSignal();
        ownerEvent.Set();
        return true;
    }

    internal static void Stop() => Stop(false);

    internal static void Stop(bool uninstall)
    {
        var wslc = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "WSL", "wslc.exe");
        if (uninstall)
        {
            Match session = Match.Empty;
            if (File.Exists(wslc))
            {
                try { session = FindSession(wslc); }
                catch (Exception error) when (!Running() && (error is IOException || error is System.ComponentModel.Win32Exception))
                {
                    // Support removal with a broken WSLC installation. The purge still checks disk sharing violations.
                    return;
                }
            }
            if (session.Success)
            {
                // Keep a handle to the verified creator before termination; the PID can be reused afterwards.
                using var host = OpenReleaseHost(int.Parse(session.Groups["pid"].Value));
                using var terminate = Process.Start(new ProcessStartInfo(wslc, "--session rokorag system session terminate")
                { UseShellExecute = false, CreateNoWindow = true })!;
                // The VM may need time to detach its storage even without individual container stops.
                if (!terminate.WaitForExit(60000) || FindSession(wslc).Success)
                    throw new IOException("The RokoRAG WSLC session did not terminate. Its disks cannot be removed.");
                if (host != null && !host.HasExited)
                {
                    try { host.Kill(); }
                    catch (InvalidOperationException) when (host.HasExited) { }
                    if (!host.WaitForExit(10000)) throw new IOException("The RokoRAG runtime host did not exit.");
                }
            }
            if (Running())
                throw new IOException("A RokoRAG runtime host is still using the installation. Close it and retry uninstall.");
            return;
        }
        if (EventWaitHandle.TryOpenExisting(EventName, out var handle))
            using (handle) handle.Set();
        WaitForStopped();
    }

    internal static void WaitForStopped()
    {
        // Control and upgrade stops allow PostgreSQL to drain before the deployment is reused.
        var timeout = Stopwatch.StartNew();
        while (Running() && timeout.Elapsed < TimeSpan.FromMinutes(5)) Thread.Sleep(250);
        if (Running()) throw new TimeoutException("RokoRAG is still stopping. Retry setup after it stops.");

        if (FindSession(Wslc).Success)
            throw new IOException("The RokoRAG WSL session is still active. Setup cannot continue until the session stops.");
    }

    static Match FindSession(string wslc)
    {
        using var sessions = Process.Start(new ProcessStartInfo(wslc, "system session list")
        { UseShellExecute = false, RedirectStandardOutput = true, CreateNoWindow = true })!;
        var output = sessions.StandardOutput.ReadToEndAsync();
        if (!sessions.WaitForExit(15000) || sessions.ExitCode != 0)
            throw new IOException("Setup could not verify that the RokoRAG WSL session stopped.");
        return Regex.Match(output.GetAwaiter().GetResult(), @"(?m)^[ \t]*\d+[ \t]+(?<pid>\d+)[ \t]+rokorag[ \t\r]*$");
    }

    static Process? OpenReleaseHost(int pid)
    {
        Process process;
        try { process = Process.GetProcessById(pid); }
        catch (ArgumentException) { return null; }
        try
        {
            _ = process.Handle;
            string releases = Path.Combine(Root, "releases") + Path.DirectorySeparatorChar;
            string path = process.MainModule?.FileName ?? "";
            if (path.StartsWith(releases, StringComparison.OrdinalIgnoreCase) &&
                Regex.IsMatch(path.Substring(releases.Length), @"\A[A-Fa-f0-9]{64}-[0-9.]+\\RokoRAG\.Setup\.exe\z", RegexOptions.IgnoreCase))
                return process;
        }
        catch (InvalidOperationException) when (process.HasExited) { }
        catch { process.Dispose(); throw; }
        process.Dispose();
        return null;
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
