using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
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
    readonly StreamWriter writer;
    readonly StreamReader reader;

    public MachineBroker()
    {
        var script = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "RokoRAG", "Setup", "machine.ps1");
        if (!File.Exists(script)) throw new InvalidOperationException("Run the RokoRAG Setup bundle to install its Windows setup components.");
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
            var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe"))
            {
                UseShellExecute = true, Verb = "runas", WindowStyle = ProcessWindowStyle.Hidden,
                Arguments = $"-NoProfile -NonInteractive -File \"{script}\" -Pipe {name} -ClientProcess {Environment.ProcessId}"
            };
            using var process = Process.Start(info) ?? throw new InvalidOperationException("Windows could not start the elevated setup process.");
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30));
            pipe.WaitForConnectionAsync(timeout.Token).GetAwaiter().GetResult();
            if (!GetNamedPipeClientProcessId(pipe.SafePipeHandle, out uint client) || client != process.Id)
                throw new UnauthorizedAccessException("Windows setup could not authenticate its elevated helper.");
            reader = new StreamReader(pipe);
            writer = new StreamWriter(pipe, new UTF8Encoding(false)) { AutoFlush = true };
        }
        catch { pipe.Dispose(); throw; }
    }

    public JsonNode Run(object command)
    {
        writer.WriteLine(JsonSerializer.Serialize(command));
        var response = JsonNode.Parse(reader.ReadLine() ?? throw new IOException("The elevated setup process ended. Retry to continue."));
        if ((bool?)response?["ok"] != true)
            throw new InvalidOperationException((string?)response?["message"] ?? "Windows setup could not complete the requested operation.");
        return response!["result"]!;
    }

    public void Dispose()
    {
        writer.Dispose();
        reader.Dispose();
        pipe.Dispose();
    }
}
