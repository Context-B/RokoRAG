namespace RokoRAG.Agent.Management;

public sealed class RegistrationException(int statusCode, string code) : Exception(code)
{
    public int StatusCode { get; } = statusCode;
    public string Code { get; } = code;
}
