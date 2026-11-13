using System.ComponentModel;
using System.Diagnostics;
using System.Diagnostics.Eventing.Reader;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Text.Json;

namespace RokoRAG.Agent.Audit;

[SupportedOSPlatform("windows")]
public sealed class WindowsAuditSink : IAuditSink, IDisposable
{
    public const string Channel = "RokoRAG/Audit";
    public const string Provider = "RokoRAG-Audit";
    public static readonly Guid ProviderId = new("35de2713-945e-460f-a03a-3ef725af996f");
    private ulong handle;
    private readonly string channel;
    private readonly string provider;
    public WindowsAuditSink() : this(ProviderId, Provider, Channel) { }
    private WindowsAuditSink(Guid id, string providerName, string channelName)
    {
        channel = channelName; provider = providerName;
        uint status = EventRegister(ref id, IntPtr.Zero, IntPtr.Zero, out handle);
        if (status != 0) throw new Win32Exception((int)status);
    }
    public void Write(AuditEvent entry)
    {
        using (var config = new EventLogConfiguration(channel))
            if (!config.IsEnabled) throw new InvalidOperationException("Audit channel is disabled.");
        string uuid = entry.EventUuid.ToString("D"), payload = JsonSerializer.Serialize(entry, AuditTrail.Json);
        if (payload.Length > 8192) throw new InvalidOperationException("Audit record exceeds its bound.");
        var descriptor = new EventDescriptor { Id = checked((ushort)entry.Action), Version = 2, Channel = 16,
            Level = 4, Keyword = 0x8000000000000000 };
        string[] fields = [uuid, payload, AuditMessage.Format(entry)];
        var allocations = fields.Select(Marshal.StringToHGlobalUni).ToArray();
        try
        {
            var data = allocations.Select((pointer, index) => new EventData {
                Pointer = (ulong)pointer.ToInt64(), Size = (uint)((fields[index].Length + 1) * 2) }).ToArray();
            uint status = EventWrite(handle, ref descriptor, (uint)data.Length, data);
            if (status != 0) throw new Win32Exception((int)status);
        }
        finally { foreach (var allocation in allocations) Marshal.FreeHGlobal(allocation); }
        // EventWrite can succeed with no enabled consumer. Confirm Windows actually retained it.
        var deadline = Stopwatch.StartNew();
        string query = $"*[System[Provider[@Name='{provider}'] and EventID={(int)entry.Action}]] and *[EventData[Data[@Name='EventUuid']='{uuid}']]";
        do
        {
            using var reader = new EventLogReader(new EventLogQuery(channel, PathType.LogName, query) { ReverseDirection = true });
            using var record = reader.ReadEvent(TimeSpan.Zero);
            if (record is not null) return;
            Thread.Sleep(20);
        } while (deadline.Elapsed < TimeSpan.FromSeconds(2));
        throw new TimeoutException("Windows audit confirmation timed out.");
    }
    public void Dispose() { if (handle != 0) { EventUnregister(handle); handle = 0; } }
    [StructLayout(LayoutKind.Sequential)]
    private struct EventDescriptor
    { public ushort Id; public byte Version, Channel, Level, Opcode; public ushort Task; public ulong Keyword; }
    [StructLayout(LayoutKind.Sequential)]
    private struct EventData { public ulong Pointer; public uint Size, Reserved; }
    [DllImport("advapi32.dll", ExactSpelling = true)]
    private static extern uint EventRegister(ref Guid providerId, IntPtr callback, IntPtr context, out ulong registration);
    [DllImport("advapi32.dll", ExactSpelling = true)]
    private static extern uint EventWrite(ulong registration, ref EventDescriptor descriptor, uint count, [In] EventData[] data);
    [DllImport("advapi32.dll", ExactSpelling = true)]
    private static extern uint EventUnregister(ulong registration);
}
