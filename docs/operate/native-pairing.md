# Native pairing protocol 3: single application gateway

The supported topology is Windows Native plus one Linux Swarm host. Rebuild and
install both applications together. Protocol 2 credentials cannot authorize
protocol 3 traffic; existing development installations require a new pairing
code. Application data, watched folders, chat settings and the Native machine
identity are retained.

## Trust boundary

The Docker application is one trusted application. Only `native-gateway` holds
its Native client certificate and private key at runtime. Root-owned setup and
maintenance retain the same key on the Linux host. There are no per-service
pairing keys, role tokens or additional RabbitMQ accounts.

Trusted consumers call `native-gateway:7445` over the private `native-access`
network, using HTTP or gRPC. Envoy connects to Native using mutual TLS, the saved
root and stable logical TLS name. The gateway publishes no host ports and does
not join the general application network. Docling, FastEmbed and audio processing
services are not attached to its network. Setup checks service membership.
This is not a claim that all document parsing is sandboxed: the trusted indexing
worker still parses some formats, and model downloads retain their existing
network behavior. A compromised trusted application component has application
access. A compromised gateway or Docker administrator can use the application
credential.

Envoy allows the application storage API and known gRPC methods; other paths,
including pairing administration, return 403. Native independently authenticates
the application and applies its operation checks. End-user tokens, Windows
consent and file authorization remain required where applicable. Transport
identity does not authorize a user to read arbitrary Windows files.

## Provider credentials and shared application authority

Provider API keys are stored in Windows Credential Manager under the Native
service account. The application stores non-secret credential references and
endpoints. Native binds each provider credential to its purpose, UUID and a hash
of the exact endpoint; a request cannot select an arbitrary Windows credential.

Console normally calls `Store` and `Status`; credential-consuming components
call `Resolve`. These are application responsibilities, not separately enforced
service permissions. All trusted consumers reaching the gateway use the same
paired application identity, which is allowed all three operations. Native does
not authenticate the originating container or enforce Console-only storage or
model-gateway-only resolution.

The private network restricts direct gateway reachability, not the operations
available to each attached service. A compromised trusted component with gateway
access can attempt to retrieve or replace a provider credential for a known UUID
and endpoint. Those references are identifiers, not authorization secrets.
`Resolve` returns raw secret bytes to the caller. Endpoint binding prevents
lookup under a different endpoint; it cannot constrain where a caller sends a
key after receiving it.

The application-to-gateway hop uses HTTP/gRPC on the private Docker network.
The gateway-to-Native hop uses mutual TLS. Only the gateway holds the application
credential at runtime; root-owned host setup and maintenance also retain it.
This design intentionally uses the whole application as the security boundary
to keep enrollment, renewal and recovery simple. It does not provide containment
between trusted application services or against a compromised Docker host.

User authentication and file authorization are separate checks. Sharing the
gateway identity does not bypass the token and Windows file-permission checks
required by document operations. Per-service segregation is not implemented or
required by the current deployment.

## Installation

1. Run elevated Windows setup. It provisions machine identity and starts Native.
2. Create a code with `scripts/create-pairing-code.ps1`. The script displays the
   endpoint and asks before authorizing replacement of an existing application.
3. Run `sudo ./setup.sh` on Linux and paste the `rokorag-pair:v3:...` code.
4. Setup fetches the public root, checks its SPKI hash, then opens a new verified
   TLS connection using the logical name before sending the secret. It persists
   its key and pending authorization before enrolling. Identical retries reuse
   that key and authorization, including after a lost response or restart.
5. Before importing the large image payload, setup checks container DNS, both
   Native TLS ports, and HTTP/gRPC through the generated Envoy gateway. Complete
   offline bundles include a small separate gateway archive for this check.
6. Setup deploys the application, verifies topology, configuration synchronization
   and Native RPCs, then installs the maintenance timer.

Native TCP 7444 (gRPC) and 7446 (HTTPS) must be reachable from Linux containers.
A Linux host's `/etc/hosts` is not inherited by containers. Use an address they
can resolve, or a reachable IP. The connection check prints the endpoint, logical
TLS name, resolved addresses and safe failure diagnostics.

## Replacement, revocation and recovery

Interactive Setup shows the saved Native address and pairing status before
verification. Choose **Change Native hostname/IP** to retain the pairing at a
new address, or **Enter a new pairing code** to explicitly replace it. A failed
enrollment or Docker connectivity check returns to these choices; retrying does
not repeat earlier installation steps or load application images prematurely.
Setup verifies the saved TLS identity before saving an address change, then
checks connectivity from Docker. Stopping retains saved settings. Runs with
`--yes` or without a terminal fail with diagnostics instead of opening this menu.

Native allows one active application pairing. A new unused code supersedes older
unused codes and captures the pairing it is authorized to replace. Creating it
leaves the existing application active. Successful enrollment commits the new
pairing and revokes the old one atomically. A stale code cannot replace a later
pairing; a consumed code cannot resurrect a revoked application.

Use the installed Linux maintenance runtime for explicit re-pairing:

```bash
sudo /opt/rokorag/runtime-<installed-version>/.venv/bin/python -m scripts.maintain \
  --config /var/lib/rokorag/installations/rokorag/settings.json --pair-again
```

Run this from that runtime directory. Generate a new code on Windows when asked.
For a protocol 2 development installation, then run setup from the protocol 3
bundle to install the new application images. No database or volume reset is
required. Missing keys require explicit re-pairing; ordinary connection failures
never cause automatic identity replacement.

`deregister-application.ps1` explicitly revokes the active pairing after
confirmation. Native rechecks authorization per request and cancels active
sessions on revocation. Folder and chat configuration have no pairing owner;
replacement invalidates old chat sessions without deleting their settings.
The configuration worker reapplies saved settings using the current pairing.

## Address changes and renewal

An address change is not a new identity. From the maintenance runtime directory:

```bash
sudo .venv/bin/python -m scripts.maintain \
  --config /var/lib/rokorag/installations/rokorag/settings.json \
  --native-endpoint https://new-host-or-ip:7446
```

The command verifies the existing pinned identity at the new address, saves it,
and updates only the gateway. `sudo ./setup.sh --native-endpoint ...` accepts the
same override during installation. Consumers keep their stable internal address.

The hourly root-owned timer renews the application certificate with the same key
and updates only the gateway's immutable Swarm secrets/config. It does not rotate
per-service keys. Interrupted updates retain a pending stack and rollback
credentials; retries are safe. An explicitly stopped installation stays stopped.
For a stopped installation, explicit re-pairing or an endpoint override saves the
new identity without starting services. Run `deploy.py update --config <settings>`
to apply the saved identity and resume the installation.

Native retains its non-exportable Windows Software KSP root, issuer and serving
keys; no TPM or machine-clone detector is introduced. Certificate renewal does
not change the root pin. Loss of Native's identity requires explicit administrator
re-establishment of trust, not silent regeneration.

## Diagnostics and verification

Gateway logs report upstream address, status, response flags and TLS failure
reason, without request URLs, headers, tokens or bodies. The configuration worker
has separate liveness and readiness: dependency failures remain visible and
retry without a health-triggered restart loop. Setup still fails if configuration
cannot synchronize; process liveness alone is not installation success.

Tests cover enrollment replay, stale authorization, single active pairing,
revocation cancellation, same-key renewal, configuration preservation, interrupted
maintenance, endpoint pin validation, secret placement and gateway topology.
An opt-in Docker test exercises actual Envoy with a TLS Native stand-in over
HTTP and HTTP/2 gRPC, including denial of pairing routes. Full Windows-service
plus Linux-VM installation, reboot and outage acceptance remains required.
