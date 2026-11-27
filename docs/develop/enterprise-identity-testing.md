<!-- doc: id=develop.enterprise-identity-testing; audience=developers; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Testing enterprise chat identity

`EnterpriseChatIdentityTests` supplies signed Entra and Okta tokens, JWKS, OBO
token responses, Graph profiles and Okta profiles through an injected HTTP
handler. No tenant, network access, account or emulator is needed, and production
endpoints and signature checks are not relaxed. From the `win-native` folder:

```powershell
dotnet test tests/RokoRAG.Agent.Architecture.Tests/RokoRAG.Agent.Architecture.Tests.csproj --filter FullyQualifiedName~EnterpriseChatIdentityTests
```

On the server side, run `tests.test_enterprise_identity`, `tests.test_chat_oauth`,
`tests.test_claude_chat`, `tests.test_search` and `tests.test_search_trace` with the
project's interpreter. These fixtures establish protocol behaviour, not live
compatibility with Claude or ChatGPT.

Before rollout, test with real providers: consent, managed client
authentication, different employees' real AD and NTFS permissions, expired
credentials, provider revocation, and failures after the SID cache expires. The
real Entra acceptance environment is described in
[architecture](architecture.md#real-entra-acceptance-environment).

The `RokoRAG.ChatIdentity` meter exposes SID cache hit and miss counters without
user identifiers.
