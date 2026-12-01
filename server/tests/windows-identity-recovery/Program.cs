using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Nodes;
using RokoRAG.IdentityRecovery;

// The live fixture owns a disposable loopback Keycloak and passes its random
// service credential on stdin. The packaged executable never exposes this entry point.
var store = Directory.CreateTempSubdirectory("rokorag-recovery-test-");
try
{
    if (args is ["--lab"])
    {
        var config = JsonNode.Parse(Console.ReadLine()!)!;
        var origin = new Uri((string)config["origin"]!);
        if (origin.Host != "127.0.0.1" || origin.Scheme != "http") return 2;
        using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false }) { BaseAddress = origin };
        var recovery = new Recovery(http, store.FullName, "test-installation", "test-operator");
        recovery.SetCredential("recovery-test", (string)config["secret"]!);
        while (Console.ReadLine() is string line)
        {
            try { Console.WriteLine(JsonSerializer.Serialize(new { result = await recovery.Run(JsonNode.Parse(line)!.AsObject()) })); }
            catch (RecoveryError error) { Console.WriteLine(JsonSerializer.Serialize(new { error = error.Message })); }
        }
        return 0;
    }
    var realm = new Realm();
    using var simulated = new HttpClient(realm) { BaseAddress = new Uri("https://example.test/identity/") };
    Recovery Session()
    {
        var recovery = new Recovery(simulated, store.FullName, "test-installation", "test-operator");
        recovery.SetCredential("recovery-test", "test-secret");
        return recovery;
    }
    var lookup = new JsonObject { ["operation"] = "lookup", ["username"] = "owner" };
    var apply = new JsonObject { ["operation"] = "apply", ["username"] = "owner", ["mode"] = "both",
        ["factor"] = "lost", ["password"] = "temporary-test-password" };
    var session = Session();
    await session.Run(lookup);
    realm.Eligible = false;
    await Reject(session, apply, "role");
    realm.Eligible = true;
    realm.Federated = true;
    await Reject(session, apply, "identity provider");
    realm.Federated = false;
    realm.Revoked = true;
    await Reject(session, apply, "maintenance credential");
    realm.Revoked = false;
    realm.AcceptPassword = false;
    await Reject(session, apply, "rejected");
    Require(realm.PasswordWrites == 0 && realm.Factors.Count == 2 && realm.Actions.Count == 1);
    realm.AcceptPassword = true;
    realm.Interrupt = true;
    await Reject(session, apply, "temporary password was set");
    Require(realm.PasswordWrites == 1 && realm.Factors.Count == 2 && realm.Actions.Contains("CONFIGURE_TOTP"));
    session = Session();
    var resumed = JsonSerializer.SerializeToNode(await session.Run(lookup))!;
    Require((bool)resumed["pending"]!["passwordSet"]!);
    apply["factor"] = "retained";
    await Reject(session, apply, "original");
    apply["factor"] = "lost";
    await session.Run(apply);
    Require(realm.PasswordWrites == 1 && realm.Factors.SetEquals(["retained"]) &&
        realm.Actions.SetEquals(["VERIFY_EMAIL", "CONFIGURE_TOTP", "UPDATE_PASSWORD"]));
    // If Keycloak commits deletion but the response is lost, reopening must
    // recognize the original credential ID and leave another enrolled device alone.
    realm.Factors.Add("lost");
    realm.LoseDeleteReply = true;
    await session.Run(lookup);
    apply["mode"] = "otp";
    await Reject(session, apply, "resume");
    session = Session();
    await session.Run(lookup);
    await session.Run(apply);
    Require(realm.Factors.SetEquals(["retained"]) && realm.PasswordWrites == 1);
    // Losing the final reply must not repeat a successful password change on retry.
    await session.Run(lookup);
    apply["mode"] = "password";
    apply["factor"] = null;
    await session.Run(apply);
    await session.Run(apply);
    Require(realm.PasswordWrites == 2 && realm.Factors.SetEquals(["retained"]));
    var receipt = JsonSerializer.SerializeToNode(await Session().Run(lookup))!;
    Require(receipt["pending"] == null && receipt["lastCompleted"] != null);
    foreach (string path in Directory.EnumerateFiles(store.FullName))
        Require(!File.ReadAllText(path).Contains("temporary-test-password") && !File.ReadAllText(path).Contains("test-secret"));
    Console.WriteLine("Passed role recheck, rejected password, interrupted combined recovery, factor selection, action preservation and audit redaction.");
    return 0;
}
finally { store.Delete(true); }

static void Require(bool condition)
{
    if (!condition) throw new InvalidOperationException("Recovery invariant failed.");
}

static async Task Reject(Recovery session, JsonObject request, string message)
{
    try { await session.Run(request); }
    catch (RecoveryError error) when (error.Message.Contains(message, StringComparison.OrdinalIgnoreCase)) { return; }
    throw new InvalidOperationException("Expected recovery to report " + message);
}

// Models a committed password change followed by a transient failure deleting one device.
sealed class Realm : HttpMessageHandler
{
    internal bool Eligible = true, AcceptPassword = true, Interrupt, Revoked, Federated, LoseDeleteReply;
    internal int PasswordWrites;
    internal HashSet<string> Factors = ["lost", "retained"], Actions = ["VERIFY_EMAIL"];

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
    {
        var path = request.RequestUri!.AbsolutePath;
        object result = new { };
        var status = HttpStatusCode.OK;
        if (path.EndsWith("/token"))
        {
            result = new { access_token = "test-token" };
            if (Revoked) status = HttpStatusCode.Unauthorized;
        }
        else if (path.EndsWith("/users")) result = new[] { new { id = "owner-id" } };
        else if (path.EndsWith("/federated-identity")) result = Federated ? new[] { new { identityProvider = "external" } } : Array.Empty<object>();
        else if (path.EndsWith("/composite")) result = new[] { new { name = Eligible ? "rokorag-identity-admin" : "reader" } };
        else if (path.EndsWith("/credentials")) result = Factors.Select(id => new { type = "otp", id });
        else if (path.EndsWith("/reset-password"))
        {
            if (!AcceptPassword) status = HttpStatusCode.BadRequest;
            else { PasswordWrites++; Actions.Add("UPDATE_PASSWORD"); }
        }
        else if (request.Method == HttpMethod.Delete)
        {
            if (Interrupt) { Interrupt = false; status = HttpStatusCode.ServiceUnavailable; }
            else
            {
                Factors.Remove(path.Split('/')[^1]);
                if (LoseDeleteReply) { LoseDeleteReply = false; status = HttpStatusCode.BadGateway; }
            }
        }
        else if (request.Method == HttpMethod.Put)
        {
            var body = await request.Content!.ReadFromJsonAsync<JsonObject>(token);
            Actions = body!["requiredActions"]!.AsArray().Select(a => (string)a!).ToHashSet();
        }
        else if (path.EndsWith("/owner-id")) result = new { id = "owner-id", username = "owner", enabled = true, requiredActions = Actions };
        else throw new InvalidOperationException("Unexpected recovery endpoint.");
        return new HttpResponseMessage(status) { Content = JsonContent.Create(result) };
    }
}
