using System.Text.RegularExpressions;
namespace RokoRAG.Agent.Audit;

internal static class AuditMessage
{
    public static string Format(AuditEvent entry)
    {
        string action = Regex.Replace(entry.Action.ToString(), "(?<=[a-z])([A-Z])", " $1");
        string actor = entry.Actor.Id is null ? entry.Actor.Kind : $"{entry.Actor.Kind} {entry.Actor.Id}";
        string target = entry.Target is null ? "" : $"\nTarget: {entry.Target}";
        return $"{action}: {entry.Outcome}.\nActor: {actor}{target}\nReason: {entry.Reason}\nOperation: {entry.OperationId:D}\nEvent reference: {entry.EventUuid:D}";
    }
}
