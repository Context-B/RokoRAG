# Native Agent trust boundary

Protocol 3 uses one paired application identity and one Envoy `native-gateway`.
See [Native pairing](../../../docs/operate/native-pairing.md) for the authoritative trust
model, provider-credential permissions, enrollment, maintenance and recovery.

The deployment renderer uses `envoy/gateway.yaml` as an input template and
replaces its listener, routes and TLS settings with the generated application
gateway configuration. The generated gateway allows known application operations
and rejects other paths with 403.

Only the gateway mounts the application certificate and private key at runtime.
Trusted consumers reach it over the private `native-access` network using HTTP
or gRPC; Envoy connects to Native using mutual TLS and the pinned Native identity.
There are no per-service certificates, role tokens, or SPIRE services.

The `native-configuration-worker` pushes saved folder and chat configuration
through the shared gateway. Root-owned host maintenance renews the application
certificate and updates the gateway. It does not issue individual service keys.
