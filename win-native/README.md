# RokoRAG Windows Agent

Host-native Windows service for RokoRAG storage access, file authorization, and credential custody. This repository is an architectural spike: it must prove the Native Agent boundary before production storage or identity credentials are entrusted to it.

## Pairing protocol 3

Native is the deployment's trust authority. Elevated setup provisions a private
machine CNG Software KSP root, issuer and serving key, restricted to the selected
service account, SYSTEM and Administrators. Nothing is installed into the Windows
root certificate store. The non-admin service renews certificates using its existing
keys. There is no TPM dependency, VM clone detection or routine pairing-key rotation.

Start the service, then create a code from elevated PowerShell:

```powershell
./scripts/create-pairing-code.ps1 -agentendpoint https://windows-host:7446
```

Paste the code into Linux setup. Enrollment completes before application images or
PostgreSQL start. Same-key retries are idempotent. File-token scripts, SPIRE, SDS,
gateway trust synchronization and the independent SPIRE recovery flow are removed.

Use `--trust-status`, `--revoke-controller <id>`, and
`--create-pairing-code --replace-controller <id>` on the installed executable for
administrator-managed replacement. Revocation is per controller and cancels its
active requests. It does not remove Docker data. See [the protocol and recovery
instructions](../docs/reference/native-protocol/enrollment.md). WSL/macOS evaluation installation is deferred;
the current topology is Windows Native plus a separate Linux Docker host.

## Projects

Native security events use the dedicated Windows `RokoRAG/Audit` channel. Sensitive
operations require confirmed recording; revocation remains available during an
outage. See [Native auditing and administrator policy](../docs/operate/audit.md),
including `--audit-status`, event categories, setup defaults, and Windows validation.

| Project | Responsibility |
|---|---|
| `RokoRAG.Agent.Host` | Windows Service host and the only composition root |
| `RokoRAG.Agent.Audit` | Required security audit flow and confirmed Windows Event Log writes |
| `RokoRAG.Agent.Audit.Resources` | Windows event manifest and compiled message resources |
| `RokoRAG.Agent.Transport` | Protobuf/gRPC adapters and application-to-method authorization |
| `RokoRAG.Agent.Management` | Local management APIs, protected storage administration, and pairing registration |
| `RokoRAG.Agent.Storage` | Local NTFS and SMB source lifecycle, inventory, reads, and events |
| `RokoRAG.Agent.FileAuthz` | Windows Authz access decisions |
| `RokoRAG.Agent.Credentials` | Windows Credential Manager broker |
| `RokoRAG.Agent.Contracts` | Generated C# types for the platform-neutral `rokorag.native.v1` protobuf contract |

The modules are separate assemblies but initially run in one process under one Windows service identity. This provides dependency and capability segregation, not protection from compromise of the Host process itself.

## Current proof surface

- Builds as a .NET 10 Windows-Service-capable ASP.NET Core host.
- Publishes versioned protobuf definitions for `AgentControl`, `StorageData`, `FileAuthorization`, and `ProviderCredential`.
- Implements `AgentControl.GetAgentInfo` and `AgentControl.ListSources` over gRPC.
- Streams direct directory entries through `StorageData.ListDirectory`; entries
  are written to the gRPC response as Windows enumeration produces them.
- Implements the standard gRPC health protocol for `rokorag.native.v1.AgentControl`, backed by Agent-state readiness.
- Implements the storage source domain and the Create, Update, Probe, Activate,
  Deactivate, Remove, Get, and List management operations.
- Accepts the complete, versioned watched-root snapshot from the paired RokoRAG
  controller and keeps it only in memory. PostgreSQL retains each stable source
  UUID and the non-secret desired configuration.
- Accepts local NTFS paths plus SMB UNC and service-visible mapped-drive paths.
- Implements read-only directory enumeration through `IStorageBindingService`
  under the Agent account, with one outstanding probe per source and five-second
  caller waits. Listing sources performs no storage I/O or cached health lookup.
- Implements the presumptive `Inactive`, `Pending`, `Active`, and `Failed`
  activation lifecycle with late-result protection. Loss of access changes an
  active source to Failed so the Console can offer Reconnect.
  See the [storage provider contract](../docs/reference/native-protocol/storage-provider.md) for success
  criteria, management authorization, and state-schema/restart behavior.
- Authenticates the paired application certificate and enforces the application
  gRPC method allowlist. Trusted Docker services share that application identity;
  forwarded service names do not establish separate permissions.
- Implements `FileAuthorization.AuthorizeChatBatch` with a provider, access token
  and up to 1,000 source-relative paths. Native resolves file-access identity
  internally and returns allow, deny, or indeterminate decisions.
- Implements `ReadSourceDocument` for authorized source-document delivery.

- Generates and persists the Agent instance UUID with pairing registration state.
- SMB probes can retry service-context access denial with stored credentials; see the storage provider contract for supported modes.

`IStorageSourceRepository` is an in-memory projection of the authoritative
PostgreSQL snapshot. File access remains unavailable until a paired controller
hydrates that snapshot after every Agent start. During upgrade, a former
`agent-state.json` is read once so the controller can import any Agent-owned roots;
the file and its previous-copy backup are deleted only after the first successful
controller hydration. Bootstrap and pairing identity remain separate from root
configuration.

## Build and test

Build and run the agent from PowerShell with the .NET SDK specified in `global.json` installed:

```powershell
.\scripts\build.ps1
.\scripts\test.ps1 -NoBuild
.\scripts\run.ps1
```

Native provisions and retains its Windows CNG root, issuer and serving identity
under the selected runtime account. The Docker application pins that identity
through protocol 3 enrollment. No SPIRE trust bundle or operating-system-wide
trusted-root installation is required for this connection.

Use [registration](../docs/reference/native-protocol/enrollment.md) and
[Native pairing](../docs/operate/native-pairing.md) for identity provisioning,
certificate renewal, replacement and recovery. Ordinary startup or updates do
not silently replace missing identity keys. Preserve the runtime account and
Native state when updating installed binaries.

Both scripts default to `Debug`; pass `-Configuration Release` to each for a Release build. The build script restores dependencies and builds the whole solution. The run script starts the built executable in the foreground; press Ctrl+C to stop it. Both scripts can be called from any working directory and return the underlying process exit code.

The run script uses the built `appsettings.json` and does not apply the IDE's `launchSettings.json`. To override settings, pass application arguments, for example `.\scripts\run.ps1 -AgentArguments @('--Agent:DataDirectory=D:\RokoRAGData')`.

All developer commands live in [scripts/](scripts/README.md). `test.ps1` builds
and runs the suite by default; use `-NoBuild` to test an existing build or
`-Filter` to select tests. It supports the same `-Configuration` option.

To build and test directly with the .NET CLI:

```powershell
dotnet restore .\RokoRAG.WinAgent.slnx
dotnet build .\RokoRAG.WinAgent.slnx --no-restore
dotnet test .\RokoRAG.WinAgent.slnx --no-build
```

The loopback management API uses port 7443. Native gRPC listens on port 7444 and
its pairing/application HTTPS listener uses port 7446. The shared Docker gateway
connects using the paired application certificate. Keep 7444 and 7446 reachable
from the Linux host under the administrator's firewall policy. The gateway has
no published Docker host port.

## Validation scope

Automated tests cover enrollment, certificate profiles, application authorization,
revocation, restart and expiry recovery. Real Windows service-account provisioning
and two-machine Linux/Windows acceptance are required before production use.

## File authorization

`FileAuthorization.AuthorizeChatBatch` accepts the chat provider, caller token,
and correlated source-relative paths. Native validates the token and resolves
the file-access identity internally. In Personal mode, document access uses the
configured Native service-account identity; the approver's login is not a
separate Windows file-access identity.

Docker filters results using Native's decisions. Denied, indeterminate, missing,
or malformed decisions must not release documents. `ReadSourceDocument` similarly
requires authorization before returning source content. The old SID-supplied
`AuthorizeBatch` declaration is not an implemented or gateway-allowed RPC.

The paired application transport identity does not replace these checks. See
[Native pairing](../docs/operate/native-pairing.md) for the shared security boundary
and [provider credentials](../docs/reference/native-protocol/provider-credentials.md) for credential permissions.

## Deployment capability discovery

The local `/management/deployment/capabilities` endpoint advertises protocol 3 and
`pairing-v3`. The public `/pairing/v3/version` endpoint reports the source release,
protocol and instance. Version checks use verified TLS after bootstrap pin validation.
See [enrollment.md](../docs/reference/native-protocol/enrollment.md) for endpoint and lifecycle details.

## Native single-user ChatGPT authentication

Chat authorization is configured by the RokoRAG Docker deployment over the paired
controller channel, not through `Agent:Chat` settings. Install/restart the updated
Native service, then select `native_single_user` in RokoRAG deployment. The initializer
applies the desired configuration and requires Native readiness before deployment
continues. Native persists these settings and runs a loopback-only OAuth host.
Changing settings revokes sessions; identical redeployments preserve consent.

Personal connectors use browser sign-in through Keycloak. Native binds document
access to its configured Windows service account; a Personal approver does not
supply a different Windows identity. Client tokens and browser document sessions
are separate from application pairing. See
[Personal sign-in](../docs/configure/chat-clients/personal-sign-in.md) and
[chat setup](../docs/configure/chat-clients/native-chat-setup.md) for current setup and validation.

# Source version

`Directory.Build.props` declares the Native product version. Normal builds and
release publishes report this same version; packaging timestamps do not override
it. Coordinated bundles record source commit IDs separately. Bump this version
when changing the supported application contract.
