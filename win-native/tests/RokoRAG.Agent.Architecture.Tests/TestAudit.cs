using System.Text.Json;
using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Architecture.Tests;

internal sealed class TestAudit : IAuditSink
{
    public List<AuditEvent> Entries { get; } = [];
    public bool Fail { get; set; }
    public int? FailAt { get; set; }
    public void Write(AuditEvent entry)
    {
        if (Fail || Entries.Count == FailAt) throw new IOException("secret-containing error must not escape");
        Entries.Add(entry);
    }
    public static AuditTrail Create() => new(new TestAudit());
}
