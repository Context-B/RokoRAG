using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace RokoRAG.IdentityRecovery;

internal class RecoveryError(string message) : Exception(message);
internal sealed class PasswordPolicyError() : RecoveryError("Keycloak rejected the temporary password. Enter a different password that meets the installation policy.");

// Only the elevated helper instantiates this client. It never accepts an API path from Control.
internal sealed class Recovery(HttpClient http, string store, string installation, string windowsAccount)
{
    const string Users = "admin/realms/rokorag/users";
    string clientId = "", secret = "";
    string? selectedName, selectedId;
    Guid operationId;
    internal void SetCredential(string id, string password) => (clientId, secret) = (id, password);

    async Task Authenticate()
    {
        http.DefaultRequestHeaders.Authorization = null;
        using var form = new FormUrlEncodedContent(new Dictionary<string,string> {
            ["grant_type"]="client_credentials", ["client_id"]=clientId, ["client_secret"]=secret });
        using var response = await http.PostAsync("realms/master/protocol/openid-connect/token", form);
        if (!response.IsSuccessStatusCode) throw new RecoveryError($"Keycloak rejected the installation maintenance credential or its token endpoint is unavailable (HTTP {(int)response.StatusCode}).");
        var body = await response.Content.ReadFromJsonAsync<JsonObject>();
        http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", (string)body!["access_token"]!);
    }

    async Task<JsonNode> Get(string path)
    {
        using var response = await http.GetAsync(path);
        if (!response.IsSuccessStatusCode) throw new RecoveryError($"Keycloak could not verify the account or its permissions (HTTP {(int)response.StatusCode}).");
        return (await response.Content.ReadFromJsonAsync<JsonNode>())!;
    }

    async Task Change(HttpMethod method, string path, object? data = null)
    {
        using var request = new HttpRequestMessage(method, path) { Content = data == null ? null : JsonContent.Create(data) };
        using var response = await http.SendAsync(request);
        if (path.EndsWith("/reset-password") && response.StatusCode == HttpStatusCode.BadRequest)
            throw new PasswordPolicyError();
        if (!response.IsSuccessStatusCode) throw new RecoveryError($"Keycloak could not complete the change (HTTP {(int)response.StatusCode}). Reopen recovery for this account to resume.");
    }

    async Task<(JsonObject User, JsonArray Factors)> Resolve(string name)
    {
        var matches = (await Get(Users + "?exact=true&username=" + Uri.EscapeDataString(name))).AsArray();
        if (matches.Count != 1) throw new RecoveryError("No matching local Identity administrator was found.");
        var path = Users + "/" + Uri.EscapeDataString((string)matches[0]!["id"]!);
        var user = (await Get(path)).AsObject();
        if (!string.Equals((string?)user["username"], name, StringComparison.OrdinalIgnoreCase) ||
            (bool?)user["enabled"] != true || user["serviceAccountClientId"] != null)
            throw new RecoveryError("Recovery requires an enabled human Identity administrator account.");
        if (user["federationLink"] != null || (await Get(path + "/federated-identity")).AsArray().Count != 0)
            throw new RecoveryError("This account uses federation. Recover sign-in through your organization's identity provider.");
        var roles = (await Get(path + "/role-mappings/realm/composite")).AsArray();
        if (!roles.Any(r => (string?)r?["name"] == "rokorag-identity-admin"))
            throw new RecoveryError("The selected account does not have the Identity administrator role.");
        var factors = new JsonArray();
        foreach (var item in (await Get(path + "/credentials")).AsArray().Where(c => (string?)c?["type"] == "otp"))
            factors.Add(new JsonObject { ["id"] = (string)item!["id"]!, ["label"] = (string?)item["userLabel"] });
        return (user, factors);
    }

    static void Save(string path, JsonObject state)
    {
        // Replace atomically so recovery survives process termination between Keycloak calls.
        string staging = path + ".new";
        using (var file = new FileStream(staging, FileMode.Create, FileAccess.Write, FileShare.None))
        { file.Write(JsonSerializer.SerializeToUtf8Bytes(state)); file.Flush(true); }
        File.Move(staging, path, true);
    }

    internal async Task<object> Run(JsonObject request)
    {
        string operation = (string)request["operation"]!;
        string name = ((string)request["username"]!).Trim();
        await Authenticate();
        Directory.CreateDirectory(store);
        // Serialize elevated recovery sessions, including when the original Control
        // process died and its helper is still finishing the previous request.
        using var exclusive = new FileStream(Path.Combine(store, "operation.lock"), FileMode.OpenOrCreate, FileAccess.Write, FileShare.None);
        var (user, factors) = await Resolve(name);
        string id = (string)user["id"]!;
        string key = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(installation + "|" + id)));
        string path = Path.Combine(store, key + ".json");
        var pending = File.Exists(path) ? JsonNode.Parse(File.ReadAllText(path))!.AsObject() : null;
        var previous = pending?["completedUtc"] == null ? null : pending;
        if (previous != null) pending = null;
        if (operation == "lookup")
        {
            selectedName = name;
            selectedId = id;
            operationId = pending == null ? Guid.NewGuid() : Guid.Parse((string)pending["operationId"]!);
            return new { username = (string)user["username"]!, factors, pending, lastCompleted = previous?["completedUtc"] };
        }
        if (operation != "apply" || name != selectedName || id != selectedId)
            throw new RecoveryError("The account changed. Look up the account again before recovery.");
        if ((string?)previous?["operationId"] == operationId.ToString())
            return new { completed = true };
        if (pending != null && (string?)pending["operationId"] != operationId.ToString())
            throw new RecoveryError("A different recovery is pending. Look up this account again.");
        string mode = (string)request["mode"]!;
        string? factor = (string?)request["factor"];
        if (mode is not ("password" or "otp" or "both")) throw new RecoveryError("Choose a recovery action.");
        if (pending != null && ((string?)pending["mode"] != mode || (string?)pending["factor"] != factor))
            throw new RecoveryError("Resume the pending recovery for the original authenticator.");
        bool changeOtp = mode != "password";
        bool present = factors.Any(f => (string?)f?["id"] == factor);
        if (changeOtp && (string.IsNullOrEmpty(factor) || (!present && pending == null)))
            throw new RecoveryError("The selected authenticator is no longer enrolled. Look up the account again.");
        var journal = pending ?? new JsonObject { ["operationId"] = operationId.ToString(), ["mode"] = mode, ["factor"] = factor };
        string userPath = Users + "/" + Uri.EscapeDataString(id);
        void Audit(string outcome) => File.AppendAllText(Path.Combine(store, "operations.jsonl"),
            JsonSerializer.Serialize(new { utc = DateTimeOffset.UtcNow, windowsAccount, username = name, id, mode, outcome }) + Environment.NewLine);
        Audit("started");
        try
        {
            if (mode != "otp" && (bool?)journal["passwordSet"] != true)
            {
                string password = (string?)request["password"] ?? "";
                if (password.Length == 0) throw new RecoveryError("Enter a temporary password.");
                Save(path, journal);
                try { await Change(HttpMethod.Put, userPath + "/reset-password", new { type = "password", value = password, temporary = true }); }
                catch (PasswordPolicyError)
                {
                    // A definitive rejection made no changes. The operator can choose another mode.
                    if (pending == null)
                    {
                        if (previous == null) File.Delete(path);
                        else Save(path, previous);
                    }
                    throw;
                }
                journal["passwordSet"] = true;
                Save(path, journal);
            }
            if (changeOtp)
            {
                // Re-read after the password change: Keycloak may just have added UPDATE_PASSWORD.
                var fresh = await Get(userPath);
                var actions = fresh["requiredActions"]?.AsArray().Select(a => (string)a!).ToList() ?? [];
                if (!actions.Contains("CONFIGURE_TOTP"))
                {
                    actions.Add("CONFIGURE_TOTP");
                    await Change(HttpMethod.Put, userPath, new { requiredActions = actions });
                }
                journal["enrollmentScheduled"] = true;
                Save(path, journal);
                if (present) await Change(HttpMethod.Delete, userPath + "/credentials/" + Uri.EscapeDataString(factor!));
                if ((await Get(userPath + "/credentials")).AsArray().Any(c => (string?)c?["id"] == factor) ||
                    !(await Get(userPath))["requiredActions"]!.AsArray().Any(a => (string?)a == "CONFIGURE_TOTP"))
                    throw new RecoveryError("Keycloak could not verify authenticator replacement. Resume recovery for this account.");
            }
            // Keep the receipt so losing the pipe after a successful write cannot repeat that write.
            journal["completedUtc"] = DateTimeOffset.UtcNow;
            Save(path, journal);
            Audit("completed");
            return new { completed = true };
        }
        catch (Exception error)
        {
            Audit((bool?)journal["passwordSet"] == true ? "incomplete after password reset" : "incomplete");
            if (changeOtp && (bool?)journal["passwordSet"] == true)
                throw new RecoveryError("The temporary password was set. Reopen recovery for this account to finish replacing the authenticator.");
            if (error is not RecoveryError && mode != "otp" && (bool?)journal["passwordSet"] != true)
                throw new RecoveryError("The password change could not be confirmed. Resume recovery with a new temporary password.");
            throw;
        }
    }
}
