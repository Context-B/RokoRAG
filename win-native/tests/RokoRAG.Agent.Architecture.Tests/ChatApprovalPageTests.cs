using Microsoft.AspNetCore.Http;
using RokoRAG.Agent.Host;
using Xunit;

namespace RokoRAG.Agent.Architecture.Tests;

public class ChatApprovalPageTests
{
    // Stable page has correct destination and nonce protected copy.
    [Theory]
    [InlineData("direct", "Direct HTTPS access")]
    [InlineData("claude", "Claude connection")]
    public void StablePageHasCorrectDestinationAndNonceProtectedCopy(string provider, string destination)
    {
        var context = new DefaultHttpContext();
        var result = (Microsoft.AspNetCore.Http.HttpResults.ContentHttpResult)ChatApprovalPage.Render(context, new string('A', 32), provider, "Claude");
        string body = result.ResponseContent!;
        Assert.Contains(destination, System.Net.WebUtility.HtmlDecode(body));
        Assert.DoesNotContain("http-equiv", body);
        Assert.Contains("Continue after approval", body);
        Assert.Contains("code.focus(); code.select();", body);
        string nonce = context.Response.Headers["X-RokoRAG-Approval-Nonce"].ToString();
        Assert.Equal(32, nonce.Length);
        Assert.Contains("nonce-" + nonce, context.Response.Headers.ContentSecurityPolicy.ToString());
        Assert.Contains("nonce=\"" + nonce + "\"", body);
        Assert.DoesNotContain("unsafe-inline", context.Response.Headers.ContentSecurityPolicy.ToString());
    }
}
