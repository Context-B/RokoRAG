using System.Diagnostics;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;

namespace RokoRAG.Deploy;

internal sealed class AcmeFailure(string message) : Exception(message);

internal static class AcmeCertificate
{
    // DNS propagation takes longer than ordinary container readiness. Match the Linux issuance window.
    internal static async Task Wait(string hostname, int port, Commands commands, string container)
    {
        var elapsed = Stopwatch.StartNew();
        bool receivedCertificate = false;
        while (elapsed.Elapsed < TimeSpan.FromMinutes(5))
        {
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(5));
            try
            {
                using var tcp = new TcpClient();
                await tcp.ConnectAsync(IPAddress.Loopback, port, timeout.Token);
                using var tls = new SslStream(tcp.GetStream());
                await tls.AuthenticateAsClientAsync(new SslClientAuthenticationOptions { TargetHost = hostname }, timeout.Token);
                return;
            }
            catch (AuthenticationException) { receivedCertificate = true; }
            catch (Exception e) when (e is SocketException or IOException or OperationCanceledException) { }
            // Report only categories; provider responses and resolver logs stay out of diagnostics.
            string log = commands.Diagnostic("logs", "--since", DateTimeOffset.UtcNow.Subtract(elapsed.Elapsed).ToUnixTimeSeconds().ToString(),
                "--tail", "35", container) ?? "";
            if (new[] { "invalid access token", "invalid api token", "authentication error", "invalid request headers", "failed to find zone", "error presenting token" }
                .Any(reason => log.Contains(reason, StringComparison.OrdinalIgnoreCase)))
                throw new AcmeFailure("The DNS challenge record could not be created. Check Cloudflare connectivity and the token's Zone Read and DNS Edit permissions for the hostname's zone.");
            if (log.Contains("rateLimited", StringComparison.OrdinalIgnoreCase))
                throw new AcmeFailure("Let's Encrypt rate-limited this certificate request. Wait for the CA retry window before applying it again.");
            await Task.Delay(TimeSpan.FromSeconds(3));
        }
        throw new AcmeFailure($"Let's Encrypt HTTPS verification timed out for {hostname}. Check the public DNS zone, TXT propagation and Cloudflare token." +
            (receivedCertificate ? " Windows could not validate the certificate served for this hostname." : " The local HTTPS listener did not complete a handshake."));
    }
}
