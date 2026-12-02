# Development registry

Run from the repository root:

```powershell
.\build.ps1 docker-win -UseRegistry
```

When `imageRepositoryPrefix` is null, the builder starts or reuses its own registry,
creates TLS, installs certificate trust on the build Docker engine, and continues.
There are no hostname, certificate, password or login prompts. To start just the
registry for troubleshooting, run `.\server\build\start-registry.ps1`.
Both scripts accept `-config PATH`; otherwise `server/build/build.local.json` takes
precedence over `server/build/build.json`. Configure `dockerCommand` there to select the
same WSL Docker engine used for building.

## Defaults and persistence

The builder discovers the Linux Docker host's IPv4 address using its routing
information. It publishes HTTPS on port 5001 with namespace `rokorag-dev`.
It prints the resulting address and where to change settings.

The container is named `rokorag-development-registry`. Images persist in the
`rokorag-development-registry-data` named volume. TLS keys and certificates are
kept in an address-specific named volume, outside the source tree and release
ZIPs. Repeated starts reuse these resources. An address change recreates only
the managed container and retains image data. A container with the same name
that lacks the builder's ownership label is never replaced.

This is an anonymous development registry, intended for a trusted development
network. TLS encrypts connections; it does not restrict who can push or pull.
Port 5001 is published on the Docker host. For authenticated organizational or
public publication, configure an external registry instead.

Helper operations require internet access for Alpine packages and registry
images. Build tools (Python/uv, Go and .NET SDK) and a working Linux Docker engine
remain prerequisites. No Docker daemon restart or insecure-registry setting is
needed. Certificate trust is scoped to this registry endpoint.

## Configuration overrides

For a stable reachable hostname/IP or a different port, add to the build config:

```json
"localRegistry": {
  "host": "registry.example.test",
  "port": 5001
}
```

The hostname must resolve to the Docker host from both the builder and test VMs.
Omit `host` for automatic address discovery. `localRegistry` is ignored when
`imageRepositoryPrefix` is set.

For a local coordinated release used only on the same PC as the Docker
engine, set `"localRegistry": { "windowsWslLoopback": true }` in the build
configuration. This creates a dedicated registry on loopback port 5002. The
builder pushes through `127.0.0.1:5002` and the local WSL session pulls the same digests
through `host.wslc.internal:5002`. The certificate covers both names, and the
legacy registry keeps its own listener, data volume, and certificate.
The Windows installer packager rejects machine-local image references because the
EXE can be copied to another PC. Its default development build ships locally
built images in a TAR beside the EXE. A Docker Hub mirror can be configured on the
build engine independently of either registry.

For a separate registry, use a repository prefix:

```json
"imageRepositoryPrefix": "docker.io/my-organization"
```

An explicit prefix uses that registry without starting a local one or changing its
trust. Authenticate using the configured Docker client when required.

## VM installation

Development ZIPs record the registry endpoint and include only its public TLS
certificate. During image preparation, deployment verifies the certificate's
bundle checksum and installs it in the target Linux Docker engine's
`/etc/docker/certs.d/HOST:PORT/ca.crt`. This works through the existing WSL/SSH
Docker transport. A different certificate already installed at that endpoint
causes an error instead of silently replacing trust. No certificate private key
or login credentials are included in the ZIP.

The VM must still have a network route to the advertised address and the port
must be allowed by the host's firewall. The builder does not change Windows
firewall rules, enable IP forwarding, or reconfigure Hyper-V switches. When WSL
NAT prevents VM access, use a reachable host address with appropriate forwarding,
or put the development registry's Docker engine on a reachable Linux host.
Certificate trust is automated; arbitrary network topology cannot be inferred.

WSL addresses can change after restart. An existing ZIP retains its original
endpoint; keep that endpoint reachable or rebuild the bundle using the new
address. For repeated VM tests use a stable configured hostname/IP.

Unmodified third-party images still come from their upstream pinned registries.
This registry is not an offline mirror.

## Existing manual registry

`compose.yml` remains available for a separately administered TLS/htpasswd
registry on port 5000. It is not used by the automatic builder. Supply its
`certs/registry.crt`, `certs/registry.key`, and bcrypt `auth/htpasswd`, then run
`docker compose -f compose.yml up -d` from this directory. Configure its complete
prefix explicitly in the builder, provision client trust, and log in normally.

References: [Distribution deployment](https://distribution.github.io/distribution/about/deploying/)
and [private CA trust](https://distribution.github.io/distribution/about/insecure/).
