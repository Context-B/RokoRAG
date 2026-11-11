# Chat setup wizard

The wizard supports Claude and ChatGPT remote Cloudflare connections. Local
connectors have separate setup guides linked from Chat clients.

1. **Connect Cloudflare tunnel:** save the tunnel UUID and token and wait for
   authenticated tunnel connectivity.
2. **Configure and verify the Cloudflare route:** copy the wizard's **Copy Path
   filter** value, configure the published hostname, save the public address and
   wait for TLS, routing, Native acknowledgement and OAuth discovery checks.
3. **Connect or verify Claude/ChatGPT:** sign in through Keycloak or confirm an
   observed request from an existing connector. No copied approval code is used.
4. **Test search and document links:** perform a search and open an original-document
   link. Sign in in the browser if prompted. Confirm the delivered document before
   finishing setup.

**Close** or **Save and close** leaves setup resumable. **Manage connection** opens
step 1, including explicit revocation. Saving changed configuration invalidates
previous verification; failed checks cannot unlock later stages.

Tests in `tests/test_chat_wizard.py` cover step routing, revision-bound evidence,
failed checks, safe retries and browser-login guidance. Live acceptance must also
exercise each client, reconnect, document access and revocation.
