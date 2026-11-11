# MCP integration

The shared MCP service exposes `search`, `list_collections`, `list_documents`,
`get_document` and `get_source_document`. It calls the backend API without direct
database access. Claude, ChatGPT and Direct HTTPS use the same authorized retrieval
behavior, with separate connection origins and grants.

- [Search API and tool contract](SEARCH_API_CONTRACT.md): schemas, limits, cursors,
  collections, filters, failures and timeouts.
- [Search acceleration](DATABASE_SEARCH_INDEXES.md): HNSW and exact fallback.
- [Personal sign-in](PERSONAL_CHAT_AUTHORIZATION.md): Keycloak, callback validation,
  issuer binding and connection isolation.
- [Native pairing](NATIVE_PAIRING.md): application credentials and document checks.
- [Claude](CLAUDE_SETUP.md), [ChatGPT](CHATGPT_SETUP.md), and
  [Direct HTTPS](DIRECT_MCP_SETUP.md): supported setup paths.

`MCP_DOCUMENT_AUTHZ_STUB=true` is rejected by deployment. Every document requires
Native authorization; dependency failures do not grant anonymous access. Personal
browser sign-in replaces copied approval codes. A local bridge is implemented;
local processing and client acceptance remain distinct deployment concerns.

Operational acceptance requires discovery, authorized and denied retrieval,
original-document delivery, reconnect, restart and revocation. Historical test
results do not certify a new installation or an untested identity mode.
