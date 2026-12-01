using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Win32.SafeHandles;

namespace RokoRAG.Setup;

internal sealed class MachineBroker : IDisposable
{
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetNamedPipeClientProcessId(SafePipeHandle pipe, out uint process);

    readonly NamedPipeServerStream pipe;
    readonly StreamReader reader;

    public MachineBroker(bool recoverIdentity = false)
    {
        // Match the loaded wizard to its own MSI payload even after same-release rebuilds.
        var build = typeof(MachineBroker).Assembly.GetCustomAttribute<AssemblyFileVersionAttribute>()!.Version;
        var machine = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "RokoRAG", "Setup", build);
        var script = Path.Combine(machine, "machine.ps1");
        var recovery = Path.Combine(machine, "recovery", "RokoRAG.IdentityRecovery.exe");
        if (recoverIdentity && !File.Exists(recovery)) throw new InvalidOperationException("Repair this Setup bundle to install administrator sign-in recovery.");
        if (!File.Exists(script)) throw new InvalidOperationException($"The machine components for wizard build {build} are missing. Repair this RokoRAG Setup bundle.");
        string name = $"RokoRAG.Setup.{Guid.NewGuid():N}";
        var security = new PipeSecurity();
        security.SetAccessRuleProtection(true, false);
        security.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null), PipeAccessRights.FullControl, AccessControlType.Deny));
        using var current = WindowsIdentity.GetCurrent();
        foreach (var sid in new[] { current.User!, new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null) })
            security.AddAccessRule(new PipeAccessRule(sid, PipeAccessRights.FullControl, AccessControlType.Allow));
        pipe = NamedPipeServerStreamAcl.Create(name, PipeDirection.InOut, 1, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous | PipeOptions.FirstPipeInstance, 0, 0, security);
        try
        {
            var info = new ProcessStartInfo(recoverIdentity ? recovery : Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe"))
            {
                UseShellExecute = true, Verb = "runas", WindowStyle = ProcessWindowStyle.Hidden,
                WorkingDirectory = machine,
                // The helper is installed locally by MSI. Scope the policy to this invocation
                // so Windows client defaults work and administrator-enforced Group Policy wins.
                Arguments = recoverIdentity ? $"{name} {Environment.ProcessId}" :
                    $"-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File \"{script}\" -Pipe {name} -ClientProcess {Environment.ProcessId}"
            };
            using var process = Process.Start(info) ?? throw new InvalidOperationException("Windows could not start the elevated setup process.");
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30));
            try
            {
                pipe.WaitForConnectionAsync(timeout.Token).GetAwaiter().GetResult();
            }
            catch (OperationCanceledException error) when (timeout.IsCancellationRequested)
            {
                if (process.HasExited)
                    throw new InvalidOperationException($"The administrator PowerShell helper exited with code {process.ExitCode} before connecting to RokoRAG Setup.", error);
                throw new TimeoutException("RokoRAG Setup waited 30 seconds for the administrator PowerShell helper to connect. The helper was still running when the wait expired.", error);
            }
            if (!GetNamedPipeClientProcessId(pipe.SafePipeHandle, out uint client) || client != process.Id)
                throw new UnauthorizedAccessException("Windows setup could not authenticate its elevated helper.");
            reader = new StreamReader(pipe);
        }
        catch { pipe.Dispose(); throw; }
    }

    public JsonNode Run(object command, Action<string>? reportProgress = null)
    {
        // Connecting precedes helper initialization. Bound delivery as well as
        // the reply in case the connected helper never starts reading commands.
        var request = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(command) + "\n");
        using (var delivery = new CancellationTokenSource(TimeSpan.FromSeconds(30)))
        {
            try { pipe.WriteAsync(request.AsMemory(), delivery.Token).AsTask().GetAwaiter().GetResult(); }
            catch (OperationCanceledException error) when (delivery.IsCancellationRequested)
            {
                throw new TimeoutException("The connected administrator helper did not accept the setup request within 30 seconds.", error);
            }
        }
        // The WSL download allows 15 minutes. Allow another five for Windows
        // servicing latency, and start a fresh deadline for each reported stage.
        return ReadReply(reader, reportProgress, reportProgress == null ? null : TimeSpan.FromMinutes(20));
    }

    static JsonNode ReadReply(StreamReader reader, Action<string>? reportProgress, TimeSpan? stageTimeout)
    {
        JsonNode? response;
        while (true)
        {
            using var timeout = stageTimeout.HasValue ? new CancellationTokenSource(stageTimeout.Value) : null;
            string? line;
            try
            {
                line = timeout == null ? reader.ReadLine() : reader.ReadLineAsync(timeout.Token).AsTask().GetAwaiter().GetResult();
            }
            catch (OperationCanceledException error) when (timeout?.IsCancellationRequested == true)
            {
                throw new TimeoutException($"The administrator helper sent no progress or result for {stageTimeout!.Value.TotalMinutes:g} minutes. Windows servicing may still be running.", error);
            }
            response = JsonNode.Parse(line ?? throw new IOException("The elevated setup process ended. Retry to continue."));
            if (response?["progress"] is not JsonValue progress) break;
            reportProgress?.Invoke(progress.GetValue<string>());
        }
        if ((bool?)response?["ok"] != true)
            throw new InvalidOperationException((string?)response?["message"] ?? "Windows setup could not complete the requested operation.");
        return response!["result"]!;
    }

    public void Dispose()
    {
        reader.Dispose();
        pipe.Dispose();
    }
}
