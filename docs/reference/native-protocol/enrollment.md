# Native trust and enrollment protocol 3

## Retained encryption keys

Installation reset retains Native encryption keys indefinitely for disaster
recovery. A Windows administrator can run the installed executable with
`--list-encryption-keys` to list installation UUIDs, purposes and last-written
timestamps. The command queries the running service's credential store and never
returns key bytes. Linux reset saves a non-secret `retained-keys/<UUID>.json`
reference beside installation state. There is no automatic expiry or key deletion.

## Application enrollment

Native accepts one paired Docker application. A single Envoy gateway presents the
application certificate for all supported HTTP and gRPC operations. Native does
not issue per-service certificates, infer roles from forwarded headers, or assign
folder/chat configuration to pairing IDs. It still enforces end-user authorization
and Windows file access rules.

## Native application identity and trust flow

Windows Native and the Linux Docker application run on separate machines. Native
issues the application's certificate, but Linux generates and retains the
application private key. No shared memory or filesystem mount connects the hosts.

```mermaid
flowchart LR
    subgraph Windows["Windows host"]
        Native["Native service<br/>Authenticates the paired application<br/>Checks operations and document access"]
        CA["Native private certificate authority<br/>Root and issuer certificates"]
        Keys["Windows private keys [D]"]
        Keys --- CA
        Keys --- Native
        CA -->|Issues certificates| Native
    end

    subgraph Linux["Linux host"]
        Setup["Root-owned setup and maintenance<br/>Enrollment and certificate renewal"]
        Identity["Protected installation identity [A]"]
        Setup -->|Stores and updates| Identity
        subgraph Swarm["Docker Swarm"]
            Secrets["Gateway credential mounts [B]"]
            Config["Gateway configuration [C]"]
            subgraph Network["Private native-access network"]
                Services["Trusted application services<br/>Console, search, workers and model gateway<br/>No individual Native certificates"]
                Gateway["Single Native gateway - Envoy<br/>Application operation allowlist<br/>No published host port"]
                Services -->|"HTTP / gRPC on port 7445"| Gateway
            end
            Secrets -->|Mounted only in gateway| Gateway
            Config -->|Public trust material| Gateway
        end
        Setup -->|Provisions from installation identity| Secrets
        Setup -->|Generates| Config
    end

    Setup -.->|"Direct HTTPS on port 7446<br/>Pairing and renewal"| Native
    Gateway <-->|"Mutual TLS<br/>HTTPS on port 7446<br/>gRPC on port 7444"| Native
```

| Reference | Component | Implementation storage |
| --- | --- | --- |
| A | Linux installation identity | `/var/lib/rokorag/installations/<stack>/identity/`: `identity.json` contains pairing metadata and Native public trust; `key.pem` contains the application private key; `client.pem` contains the application certificate and issuer chain. |
| B | Gateway credential mounts | Docker Swarm secrets mounted only in the gateway as `/run/secrets/native_key` and `/run/secrets/native_certificate`. These are provisioned from the installation identity in A. |
| C | Gateway configuration | Generated configuration mounted at `/etc/envoy/workload.yaml`, containing Native's address, public root, logical TLS name, allowed routes and credential mount paths. |
| D | Windows private keys | Non-exportable root, issuer and serving keys in Windows CNG Software KSP, accessible to the Native runtime account, SYSTEM and Administrators. These private keys are not sent to Linux. |

`<stack>` defaults to `rokorag`. The Linux identity directory is root-owned with
permissions `0700`; identity files are created with permissions `0600`.
The application identity consists of the metadata, private key and certificate
together, not `identity.json` alone. During incomplete enrollment, `identity.json`
also holds the pending authorization secret; that secret is removed after the
completed pairing is saved. Treat the directory as sensitive throughout its
lifetime. The host's `key.pem` is unencrypted and protected by filesystem access
controls; Docker's protection of its separate secret copy does not encrypt A.

Solid connections show the runtime and credential provisioning paths. The dashed
connection is the direct setup/maintenance path; pairing and renewal do not pass
through the gateway. The diagram's service list is illustrative. Deployment
explicitly controls membership of the private gateway network.

The gateway verifies Native using its pinned public root and logical TLS name.
Native verifies the gateway's application certificate and active pairing. This
authenticates the application as a whole, not each originating container. Document
operations still require the appropriate user token and Native file-access checks.
Private keys are secrets; the root certificate, certificate identifiers and TLS
name are public identity material.

Certificates contain SPIFFE-format URI identifiers. Native issues and validates
them itself. This flow uses neither SPIRE nor workload attestation nor the SPIFFE
Workload API. The URI identifies a certificate subject; it is not a credential
on its own.

## Pairing, normal requests and renewal

```mermaid
sequenceDiagram
    actor Admin as Administrator
    participant Host as Linux setup / maintenance
    participant Native as Windows Native
    participant Gateway as Shared Envoy gateway
    participant App as Trusted application services

    rect rgb(240, 245, 250)
        Note over Admin,App: Initial pairing
        Admin->>Native: Create short-lived pairing authorization
        Native-->>Admin: Pairing code with endpoint, root pin and authorization
        Admin->>Host: Paste code into Linux setup
        Host->>Native: Retrieve public root
        Native-->>Host: Public root certificate
        Host->>Host: Verify root pin and establish verified TLS to Native
        Host->>Host: Generate and save application key and pending authorization
        Host->>Native: HTTPS: authorization and signed certificate request
        Native->>Native: Validate authorization and assign application identity
        Native-->>Host: Application certificate and issuer chain
        Host->>Host: Verify certificate binding and save completed pairing
        Note over Host,Native: Application private key stays on Linux; Native private keys stay on Windows
        Host->>Gateway: Provision certificate/key as Docker secrets and public trust config
    end

    rect rgb(240, 250, 240)
        Note over Admin,App: Normal application requests
        App->>Gateway: HTTP / gRPC on private network
        Gateway->>Native: Allowed operation over mutually authenticated TLS
        Native->>Native: Check active pairing, operation and required document authorization
        Native-->>Gateway: Result
        Gateway-->>App: Result
    end

    rect rgb(250, 245, 235)
        Note over Admin,App: Certificate renewal by host maintenance
        Host->>Native: Request renewal challenge over verified HTTPS
        Native-->>Host: Challenge bound to this application and Native identity
        Host->>Host: Validate challenge and sign with existing application key
        Host->>Native: Submit signed challenge
        Native->>Native: Verify key possession and active pairing
        Native-->>Host: Renewed application certificate
        Host->>Host: Validate and save renewed certificate
        Host->>Gateway: Update versioned secrets/configuration
        Note over Gateway,App: Same application identity and internal gateway address
    end
```

Renewal proves possession of the existing application key and does not require a
new pairing code. Revoked applications cannot renew. Host maintenance retains the
key, so application services do not need their own enrollment or renewal flows.
See [Native pairing](../../operate/native-pairing.md) for the complete trust
boundary, operational commands and recovery procedures.

## Identity provisioning and compatibility

Elevated Windows setup provisions non-exportable machine RSA-3072 CNG Software
KSP root, issuer and serving keys, ACL'd to the service account, SYSTEM and
Administrators. The service runs without administrator rights. No TPM, clone
fingerprint or Windows trusted-root installation is required. Certificates renew
using their existing keys.

Public trust state remains in `identity/native-trust-v2.json` to preserve the
machine identity across this development upgrade. Its stored protocol is now 3.
Opening protocol 2 state retires its old pairings and unused authorizations, while
retaining the root and configuration. Both applications need matching protocol 3
builds and a new explicit pairing. Do not delete indexed data to repair pairing.

## Enrollment and replacement

Run `scripts/create-pairing-code.ps1` from an elevated terminal. It displays the
endpoint and checks the running Agent's pairing status. If already paired, it
asks whether to authorize replacement. Creating the code leaves current access
active. Only the latest unused code is accepted. It is bound to the current
pairing generation and expires after 30 minutes. Enrollment atomically activates
the new pairing and revokes the old one. A consumed authorization can retry with
the same application ID and key, but cannot resurrect a revoked pairing.

The pasteable prefix is `rokorag-pair:v3:`. Linux pins the root SPKI and validates
the stable logical TLS name before sending its authorization secret and signed
CSR to `/pairing/v3/enroll`. Native assigns the application SAN; CSR-requested
identities are ignored. There is no role issuance endpoint. The host maintenance
client uses challenge/proof-of-possession renewal with the same application key;
revoked applications cannot renew. Pairing endpoints are not forwarded by Envoy.

Certificates retain their existing `spiffe://rokorag.local/...` URI identifiers
as part of the protocol-3 wire format. Native issues and validates these
certificates itself; the URI spelling does not imply a SPIRE dependency.
Removing obsolete SPIRE lifecycle code does not change issued certificates,
stored identity fields, root pins or enrollment validation, and does not require
re-pairing an existing protocol-3 installation.

## Revocation and address changes

`deregister-application.ps1` confirms before revoking the active application.
Authorization is rechecked per request, and revocation cancels active streams.
Chat session generation is separate from configuration: replacement invalidates
old sessions, preserves settings and permits the newly paired application to
reapply them. A delayed disconnect for the old pairing cannot stop the new one.

Native listens on TCP 7444 for gRPC and 7446 for HTTPS. The Docker gateway is the
only runtime container holding the application credential. Root-owned Linux setup
and maintenance also retain the application key, certificate and Native trust
metadata in the protected installation identity directory. Changing the endpoint
uses Linux setup/maintenance `--native-endpoint` and verifies the same pinned
identity; it does not require another pairing code. Keep the required ports
reachable under the administrator's firewall policy.

## Future deployment option: WSL containers

**Status: Watch.** Adoption is deferred until deployment is compatible.

Track direct WSL containers as a future supported deployment option for RokoRAG.
Microsoft's [September 29, 2026 GA announcement](https://blogs.windows.com/windowsdeveloper/2026/09/29/wsl-containers-now-generally-available/)
lists Compose support as future work and does not establish Docker Swarm support.
Revisit this option when Microsoft releases Compose support or announces relevant
orchestration capabilities; the current Docker deployment remains the supported
approach until compatibility is validated.

Compose support alone is insufficient for adoption. The deployment documented
above relies on Swarm secrets, configuration mounts and a private gateway network.
Before adding WSL containers support, validate:

- Compatible orchestration, protected credential provisioning and renewal, and
  configuration mounts with equivalent access controls.
- Persistent storage, isolated application networking and connectivity to Windows
  Native over the required HTTPS and gRPC ports.
- Pairing, certificate renewal and recovery after container and Windows restarts.
- The trust boundary when Linux containers and Native run on the same Windows
  machine, including a review of this document's separate-host and filesystem
  isolation assumptions.

This is a documentation watch item, not scheduled monitoring or an enabled runtime
feature.

## Validation

See [installer acceptance scenarios](../../develop/acceptance-scenarios.md) for deployment verification.

Tests exercise real Kestrel enrollment, restart/replay behavior, single-pairing
replacement, CSR identity assignment, revocation cancellation, certificate renewal
and configuration preservation. Clean Windows-service/Linux-VM installation,
reboot and outage acceptance remains a separate required deployment check.

## Chat login is separate from application pairing

The application certificate above authenticates Linux to Native. It is not the
Keycloak login token or an MCP access token.

```mermaid
sequenceDiagram
    participant Browser
    participant Entry as Local HTTPS or Cloudflare entry
    participant Console as Personal login broker
    participant Keycloak
    participant Native
    Browser->>Entry: Authorize using this connection's hostname
    Entry->>Console: Provider and configured origin
    Console->>Console: Bind client, issuer, callback and single-use transaction
    Console-->>Browser: Login at this origin /identity
    Browser->>Entry: Keycloak login
    Entry->>Keycloak: Overwrite forwarding headers with validated origin
    Keycloak-->>Browser: Return code to this origin /personal/callback
    Browser->>Console: Callback through the same entry
    Console->>Keycloak: Exchange code using the same origin context
    Console->>Console: Verify signature, issuer, audience, nonce and approval role
    Console->>Native: Approve via paired application connection
    Native-->>Browser: Complete client OAuth authorization
```

| Credential | Purpose | Address binding |
| --- | --- | --- |
| Application certificate | Authenticate the Linux application to Native | Paired application identity, unchanged by chat login |
| Keycloak ID token | Verify Personal approval authority | Exact issuer and OAuth client for the selected login connection |
| Native MCP access/refresh tokens | Authorize chat requests | Separate local (`direct`), Claude remote and ChatGPT remote grants and resources |
| Browser document session | Open citations | Existing connection-specific browser authorization |

Console and local login remain on the server HTTPS address. A remote connection
uses its own tunnel; it cannot move the deployment's shared login address. The
proxy validates the host against configuration before supplying Keycloak headers.
The broker binds the expected issuer before login, never from an unverified token.
See [Personal sign-in](../../configure/chat-clients/personal-sign-in.md) for setup
and migration details.
