using System.Threading.Channels;
using RokoRAG.Agent.Management;

namespace RokoRAG.Agent.Host;

// Never acquire the chat configuration lock while holding the authority lock.
// Durable controller status rejects new requests immediately; the queue also
// closes existing chat hosts and invalidates saved grants.
[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class ControllerRevocationWorker : BackgroundService
{
    private readonly Channel<Guid> pending = Channel.CreateUnbounded<Guid>();
    private readonly NativeTrustAuthority authority;
    private readonly ChatRuntime chat;
    private readonly ClaudeChatRuntime claude;
    private readonly ILogger<ControllerRevocationWorker> logger;
    private readonly DirectChatRuntime? direct;

    public ControllerRevocationWorker(NativeTrustAuthority authority, ChatRuntime chat,
        ClaudeChatRuntime claude, ILogger<ControllerRevocationWorker> logger, DirectChatRuntime? direct = null)
    {
        this.authority = authority; this.chat = chat; this.claude = claude; this.logger = logger;
        this.direct = direct;
        authority.ControllerRevoked += Enqueue;
    }
    private void Enqueue(Guid controller) => pending.Writer.TryWrite(controller);
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        await foreach (var controller in pending.Reader.ReadAllAsync(stoppingToken))
        {
            try { await chat.Disconnect(controller); await claude.Disconnect(controller); if (direct is not null) await direct.Disconnect(controller); }
            catch (Exception error) when (!stoppingToken.IsCancellationRequested)
            {
                logger.LogError(error, "Cannot close revoked controller chat hosts; retrying.");
                await Task.Delay(TimeSpan.FromSeconds(1), stoppingToken);
                Enqueue(controller);
            }
        }
    }
    public override void Dispose()
    {
        authority.ControllerRevoked -= Enqueue;
        base.Dispose();
    }
}
