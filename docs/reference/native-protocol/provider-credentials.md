# Provider credentials

The RokoRAG Console owns model-source metadata. Native stores provider API keys
in Windows Credential Manager under its service account. Users enter keys in
masked Console fields. The Console forwards them transiently through the shared
Native gateway; model-provider keys are not persisted in model database records
or deployment settings.

`rokorag.native.v1.ProviderCredential` exposes three operations:

| Operation | Result | Normal application use |
| --- | --- | --- |
| `Store` | Writes an endpoint-bound key and returns confirmation | Console key entry and replacement |
| `Status` | Returns availability and a non-secret version | Console credential checks |
| `Resolve` | Returns the raw key and version | Model gateway and tunnel credential consumers |

These uses are not per-service access restrictions. The gateway and Native allow
all three operations for the paired application identity. A trusted service with
gateway access is not distinguished from another trusted application service.
See [Native pairing and the application trust boundary](../../operate/native-pairing.md)
for network membership, TLS, credential custody, and recovery.

Credential targets contain the `ProviderApiKey` purpose, UUID, and a hash of the
exact endpoint. Changing the endpoint selects a different binding and requires
storing a key for that binding. The request cannot select a storage credential
alias or an arbitrary Windows Credential Manager target. The OS credential write
timestamp supplies the version; replacement is one OS write.

Endpoint binding controls lookup, not subsequent use. A compromised trusted
component that knows a binding and can reach the gateway can attempt to resolve
or replace it. Once returned, the raw key can be misused outside RokoRAG. The
credential UUID is not an authorization secret. This implementation deliberately
trusts the application as a whole rather than maintaining independent service
identities.

Native clears its temporary storage and credential-lease buffers when finished.
This is not an end-to-end secure-memory guarantee: callers receive raw secrets
and may retain copies during requests or in application caches. See
[runtime model configuration](../../configure/models/model-sources.md) for cache and
replacement behavior.

Provider keys do not use Native dialogs or the local storage-credential pipe.
Use **Test connection** after saving: presence alone does not prove the provider
accepts a key. This RPC contract has no key-deletion operation.

Python bindings are generated from
`contracts/rokorag/native/v1/provider_credential.proto`.
