# MCP integration

The shared MCP service exposes `search`, `list_collections`, `list_documents`,
`get_document` and `get_source_document`. It calls the backend API without direct
database access. Claude, ChatGPT and Direct HTTPS use the same authorized retrieval
behavior, with separate connection origins and grants.

- [Search API and tool contract](../../reference/search-api.md): schemas, limits, cursors,
  collections, filters, failures and timeouts.
- [Search acceleration](../../operate/search-indexes.md): HNSW and exact fallback.
- [Personal sign-in](personal-sign-in.md): Keycloak, callback validation,
  issuer binding and connection isolation.
- [Native pairing](../../operate/native-pairing.md): application credentials and document checks.
- [Claude](claude-remote.md), [ChatGPT](chatgpt-remote.md), and
  [Direct HTTPS](direct-https.md): supported setup paths.

`MCP_DOCUMENT_AUTHZ_STUB=true` is rejected by deployment. Every document requires
Native authorization; dependency failures do not grant anonymous access. Personal
browser sign-in replaces copied approval codes. A local bridge is implemented;
local processing and client acceptance remain distinct deployment concerns.

Operational acceptance requires discovery, authorized and denied retrieval,
original-document delivery, reconnect, restart and revocation. Historical test
results do not certify a new installation or an untested identity mode.
