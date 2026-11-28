<!-- The bundled HTML is a release snapshot of this guide. -->
<h1>Connect Claude to your documents</h1>
<p>Use <strong>Chat clients → Add a chat client</strong>. Choose Claude, then <strong>Claude Web or Desktop App through Cloudflare tunnel</strong>. Edit the suggested connection name and select Next.</p>
<p>This live wizard prototype guides <strong>Single Windows user</strong> deployments. Enterprise SSO needs separate validation in an enterprise environment. It does not use the signed-in Claude account as your Windows identity.</p>
<nav><a href="#new-setup">New setup</a> · <a href="#repair">Repair a connection</a> · <a href="#terms">What the names mean</a></nav>
<h2 id="new-setup">New setup</h2>
<p>You need a running RokoRAG deployment with MCP enabled, a paired Windows Native app, console administrator access, an indexed document, and a Cloudflare-managed domain. One Claude Cloudflare connection is currently supported. If it already exists, select Resume setup.</p>
<h3>1. Connect Cloudflare tunnel</h3>
<ol>
<li>In Cloudflare, go to <strong>Networking → Tunnels</strong>, then create or select a remotely managed cloudflared tunnel.</li>
<li>Copy its tunnel UUID into RokoRAG. At Cloudflare's connector installation screen, copy the complete tunnel token. Paste only the token, not the installation command. Remove <code>cloudflared.exe service install</code> from the copied string.</li>
<li>Select Save and verify. Native stores the token; RokoRAG runs cloudflared. Do not install another connector yourself.</li>
<li>Wait for an authenticated Cloudflare tunnel connection before selecting Next. A running process alone is not success.</li>
</ol>
<p>The saved token appears as ***************. Use Replace token to change it. Surrounding whitespace is trimmed; whitespace inside the token is rejected.</p>
<h3>2. Configure and verify the Cloudflare route</h3>
<ol>
<li>In <strong>Networking → Tunnels</strong>, select your tunnel and open <strong>Published application routes</strong>. Add a route for your chosen hostname, or edit its existing route.</li>
<li>Set service type HTTP and service address <code>mcp-claude:8025</code> (or <code>http://mcp-claude:8025</code> if the field includes the scheme).</li>
<li>In the <strong>Path</strong> field, paste the filter from the wizard. For an existing connection, replace the old filter; this version includes the setup verification endpoint.Use the wizard’s <strong>Copy Path filter</strong> button to copy it exactly.</li>
<li>Save the route in Cloudflare, then verify its HTTPS address in the same RokoRAG step. Next is enabled only when verification passes.</li>
</ol>
<h4>Verify the public address</h4>
<ol>
<li>Enter the HTTPS address you configured in Cloudflare, confirm the address change, and select <strong>Save and verify public address</strong>. For an unchanged saved address, select <strong>Verify Public Address</strong>; its confirmation remains checked.</li>
<li>Wait for Native acknowledgement, public DNS/TLS, routing to this installation, and OAuth discovery checks to pass. Then select Next.</li>
</ol>
<p>Do not route this hostname to the console, Windows Native port or Linux VM address. Keep the MCP and OAuth routes reachable without an additional Cloudflare Access browser login; RokoRAG performs its own authorization.</p>
<h3>3. Connect or verify Claude</h3>
<p>Tracking starts automatically. If your connector already exists, refresh its tools in Claude or make a request. RokoRAG shows the successful request type and time; confirm that you initiated it to enable Next. You do not need to recreate a working connector. Dismissing the dialog leaves a Confirm this request button.</p>
<ol>
<li>In Claude, open <strong>Settings → Customize</strong>, select <strong>Connectors</strong>, then press <strong>+ Add</strong> to add a custom connector. Copy the MCP URL from RokoRAG; it ends in <code>/mcp</code>.</li>
<li>Choose Sign in now and Register automatically where offered. Do not enter the Cloudflare token as an OAuth client secret.</li>
<li>Sign in on the Keycloak page with an account authorized to grant Personal access.</li>
<li>Authorization completes automatically and returns to Claude. There is no code to copy into Console.</li>
<li>Wait for the wizard to observe a successful token exchange before selecting Next. Approval alone is not completion.</li>
</ol>
<p>If authorization fails or expires, select Check again before starting authorization again in Claude. This clears the attempt's evidence, not previously granted access. Reloading the page preserves the current attempt.</p>
<h3>4. Test search and document links</h3>
<ol>
<li>In a conversation using the connector, ask Claude to search for a known indexed document.</li>
<li>Open an original-document link in Claude's search results.</li>
<li>The browser reuses its RokoRAG sign-in. If it has no valid session, sign in and the document opens automatically.</li>
<li>Check Verification results for the search, original-document link, and delivery. Select <strong>Confirm and finish setup</strong> once the expected original file opens correctly.</li>
</ol>
<p>Back lets you correct previous settings. Close or Save and close lets you resume later. Saving changed configuration invalidates its prior verification.</p>
<h2 id="repair">Repair an existing connection</h2>
<p>Open Chat clients and select Resume setup, Review setup or Manage connection. The wizard shows the failed or incomplete stage. Technical details have their own scrollbar and a Copy diagnostics button. Do not replace credentials merely because a later stage fails.</p>
<h3 id="repair-tunnel">Cloudflare connection failure</h3>
<p>If Cloudflare rejects credentials, replace the token and Save and verify. Check that the token belongs to the saved tunnel UUID. If the manager has not reported recently, check the tunnel-manager service. If connection remains unconfirmed, check outbound connectivity and the connector output. An unclassified connection failure is not proof of a bad token.</p>
<h3 id="repair-native">Native configuration failure</h3>
<p>Check that Native is paired, running and reachable by the configuration worker. The wizard waits for acknowledgement of the current configuration. An old acknowledgement does not unlock authorization.</p>
<h3>Public-address failure</h3>
<p>Each step shows its own checks. A failed attempt remains labelled Previous attempt until you run verification again. The verification failure shows the exact requested URL. A RokoRAG backend failure is a service error, not evidence of a Cloudflare Path filter problem. Check the hostname DNS record, HTTPS certificate, Cloudflare route destination and complete Path filter. A 404 can also mean the updated MCP service has not been deployed. HTTP 401/403 on the public route may indicate an additional access policy; the status alone does not establish which service generated it. Correct the indicated problem and retry Save and verify public address.</p>
<h3>Claude authorization failure</h3>
<p>Check that the MCP URL matches the verified public address. First try refreshing tools on the existing connector and confirming the detected request. If authentication fails or the code expired, reconnect and authorize again in Claude. Revoke Claude access in Manage connection is available when you deliberately want all existing Claude connectors to authorize again.</p>
<h3>Search or document-link failure</h3>
<p>Successful tunnel checks do not prove search. Confirm that the document is indexed and accessible to Native's bound Windows user. For a document link, check browser approval and routing separately. Keep the wizard open and retry the failed operation; Finish remains unavailable until the required evidence arrives.</p>
<h2 id="terms">What the names mean</h2>
<table><thead><tr><th>Name</th><th>Purpose</th></tr></thead><tbody>
<tr><td>Cloudflare tunnel UUID and token</td><td>Connect RokoRAG's cloudflared process to Cloudflare. Store the token only in RokoRAG/Native.</td></tr>
<tr><td>Public address</td><td>The HTTPS origin, such as https://rokorag.example.com.</td></tr>
<tr><td>MCP URL</td><td>The public address plus /mcp, entered in Claude.</td></tr>
<tr><td>OAuth access token</td><td>Issued after authorization and sent by Claude on MCP requests. It is separate from the Cloudflare token.</td></tr>
<tr><td>Browser approval</td><td>Authorizes the browser opening original-document links; it is separate from Claude's authorization.</td></tr>
</tbody></table>
