using System.Net;
using System.Security.Cryptography;

namespace RokoRAG.Agent.Host;

/// <summary>Stable consent page: copying must never race a timed reload.</summary>
public static class ChatApprovalPage
{
    public static IResult Render(HttpContext context, string code, string provider, string displayName)
    {
        string nonce = Convert.ToHexString(RandomNumberGenerator.GetBytes(16));
        context.Response.Headers["X-RokoRAG-Approval-Nonce"] = nonce;
        context.Response.Headers.ContentSecurityPolicy =
            $"default-src 'none'; form-action 'self'; frame-ancestors 'none'; script-src 'nonce-{nonce}'";
        string destination = provider == "direct"
            ? "Chat clients → Direct HTTPS access → Authorize a new client"
            : "Chat clients → your " + displayName + " connection → Authorize";
        return Results.Content($$"""
            <!doctype html><html><head><meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <title>Approve RokoRAG connection</title></head><body>
            <h1>Approve your chat connection</h1>
            <p>This grants document search access using your Windows permissions until you revoke the connection.</p>
            <ol><li>Open the <strong>RokoRAG Console</strong> in another tab.</li>
            <li>Go to <strong>{{WebUtility.HtmlEncode(destination)}}</strong>.</li>
            <li>Paste the code below into <strong>Approval code</strong>, confirm that you initiated the request, and select <strong>Approve access</strong>.</li>
            <li>Return here and select <strong>Continue after approval</strong>.</li></ol>
            <p>This is a connection approval code. The Citation URLs browser approval form will not accept it.</p>
            <p><label for="approval-code">Connection approval code</label><br>
            <input id="approval-code" readonly size="34" autocomplete="off" spellcheck="false" value="{{WebUtility.HtmlEncode(code)}}">
            <button id="copy-code" type="button">Copy code</button></p>
            <p id="copy-status" role="status" aria-live="polite"></p>
            <p><a href="">Continue after approval</a></p>
            <p>The request expires five minutes after it was started. If it expires, restart authorization in your chat application.</p>
            <p>This page will stay still while you copy the code. Only approve a request you initiated.</p>
            <p>Client: {{WebUtility.HtmlEncode(displayName)}}. Permission: Search documents.</p>
            <noscript><p>Select the code and copy it manually, then use Continue after approval.</p></noscript>
            <script nonce="{{nonce}}">
            document.getElementById('copy-code').addEventListener('click', async () => {
                const code = document.getElementById('approval-code');
                const status = document.getElementById('copy-status');
                try {
                    await navigator.clipboard.writeText(code.value);
                    status.textContent = 'Code copied.';
                } catch (_) {
                    code.focus(); code.select();
                    status.textContent = 'Press Ctrl+C (Command+C on Mac) to copy the selected code.';
                }
            });
            </script></body></html>
            """, "text/html");
    }
}
