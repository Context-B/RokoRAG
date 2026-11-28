<!-- doc: id=records.okta-managed-authorization; audience=developers; status=deferred design record -->

# Okta managed authorization for Claude (deferred)

> Design record. The code is retained but real-provider integration is deferred;
> Entra is the supported enterprise path. Not instructions for users.

Okta is an explicit Claude-only deployment mode with OpenAI disabled.

1. Integrate AD with Okta and map each user's `objectSid` to an administrator-managed
   profile attribute, default `adSid`. Do not use a session `sid`, email address,
   or a user-editable attribute as the Windows identity.
2. Create an Okta OAuth service application for Native's directory lookup. Register
   an RSA public key and grant `okta.users.read` plus administrative permissions
   restricted to the relevant users. Retain the private key in PEM form for Native.
   The service credential permits identity lookup, not document access.
3. Configure the RokoRAG resource authorization server in Okta and allow the Claude
   client, users and groups through Cross App Access. The authorization-server
   audience is the exact RokoRAG public HTTPS origin; the resource is that origin
   plus `/mcp`. Grant `rokorag.search`. Match trailing slashes exactly to discovery.
4. Select **Okta managed authorization** in RokoRAG. Enter the Okta organization
   origin without a trailing slash, directory service client ID, signing key ID,
   mapped SID attribute, and managed connector client ID. Enter the RSA private key
   and the shared managed connector client secret. This implementation uses a
   pre-registered managed client with `client_secret_post`; its ID must match the
   signed ID-JAG `client_id`.
5. Enable managed authorization for RokoRAG in Claude and run its connection test.
   Native advertises the ID-JAG grant profile and accepts the JWT bearer grant at
   `/oauth/token`, issuing five-minute access tokens without SIDs.

The implementation uses one Okta organization and direct immutable Okta user IDs
in ID-JAG subjects. It does not infer account mappings from email or configure
customer Okta or Claude integrations. ID-JAG replay protection persists across
Native restarts. **Revoke chat access** invalidates existing Okta RokoRAG tokens,
but an authorized client can obtain new ones.

See [architecture](../../develop/architecture.md#deferred-okta-implementation)
for the protocol design.
