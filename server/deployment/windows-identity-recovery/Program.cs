using System.IO.Pipes;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Win32.SafeHandles;

namespace RokoRAG.IdentityRecovery;

internal static class Program
{
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe, out uint process);

    static async Task<int> Main(string[] args)
    {
        using var identity = WindowsIdentity.GetCurrent();
        if (!new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator)) return 5;
        const string prefix = "RokoRAG.Setup.";
        if (args.Length != 2 || !args[0].StartsWith(prefix, StringComparison.Ordinal) ||
            !Guid.TryParseExact(args[0][prefix.Length..], "N", out _) || !uint.TryParse(args[1], out var pid)) return 2;
        using var pipe = new NamedPipeClientStream(".", args[0], PipeDirection.InOut, PipeOptions.Asynchronous,
            TokenImpersonationLevel.Identification);
        await pipe.ConnectAsync(20000);
        if (!GetNamedPipeServerProcessId(pipe.SafePipeHandle, out var server) || server != pid) return 5;
        using var reader = new StreamReader(pipe);
        using var writer = new StreamWriter(pipe, new UTF8Encoding(false)) { AutoFlush = true };
        using var transport = new SocketsHttpHandler { UseProxy = false, AllowAutoRedirect = false };
        transport.ConnectCallback = async (ctx, ct) =>
        {
            // WSLC publishes the selected installation on a local port. Keep its hostname for SNI.
            var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            try { await socket.ConnectAsync(IPAddress.Loopback, ctx.DnsEndPoint.Port, ct); return new NetworkStream(socket, true); }
            catch { socket.Dispose(); throw; }
        };
        using var client = new HttpClient(transport) { Timeout = TimeSpan.FromSeconds(20) };
        var store = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "RokoRAG", "Sign-in recovery");
        Recovery? recovery = null;
        string? line;
        while ((line = await reader.ReadLineAsync()) != null)
        {
            try
            {
                var request = JsonNode.Parse(line)!.AsObject();
                object result;
                if (recovery == null)
                {
                    var origin = new Uri((string)request["origin"]!);
                    if (origin.Scheme != "https" || origin.AbsolutePath != "/" || origin.UserInfo != "" ||
                        origin.Query != "" || origin.Fragment != "") throw new RecoveryError("Invalid installation address.");
                    var pin = Convert.FromHexString((string)request["certificate"]!);
                    // The installation owner has checked the chain and hostname. Its private CA may
                    // be absent from the alternate administrator's Windows certificate store.
                    transport.SslOptions.RemoteCertificateValidationCallback = (_, cert, _, _) =>
                        cert != null && CryptographicOperations.FixedTimeEquals(cert.GetCertHash(HashAlgorithmName.SHA256), pin);
                    client.BaseAddress = new Uri(origin, "identity/");
                    var credential = request["credential"]!;
                    string clientId = (string)credential["client_id"]!;
                    recovery = new Recovery(client, store, origin.AbsoluteUri + "|" + clientId, identity.Name);
                    recovery.SetCredential(clientId, (string)credential["client_secret"]!);
                    result = new { ready = true };
                }
                else result = await recovery.Run(request);
                await writer.WriteLineAsync(JsonSerializer.Serialize(new { ok = true, result }));
            }
            catch (Exception error)
            {
                // HTTP bodies and input records may contain credentials. Return only curated messages.
                string message = error is RecoveryError ? error.Message :
                    error is HttpRequestException or OperationCanceledException or AuthenticationException ?
                    "The local identity service could not be reached securely. Check its status and retry recovery." :
                    "Recovery could not finish. Reopen recovery for the same account to check its progress.";
                await writer.WriteLineAsync(JsonSerializer.Serialize(new { ok = false, message }));
            }
        }
        return 0;
    }
}
