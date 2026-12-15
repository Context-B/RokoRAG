# Configure image sources before building RokoRAG

The developer build pushes locally built and modified images to a writable OCI registry. The Linux and Windows installers pull the same linux/amd64 manifest digests. Set up the two endpoints below before running the build. Substitute DNS names reachable from the builder, its Linux engine, and the target VM. The example hostnames are placeholders.

## One-time Proxmox setup

**Docker Hub cache.** On the guest running the existing cache, check its Distribution configuration for `proxy.remoteurl: https://registry-1.docker.io`. Keep its current data volume. Run `docker info --format '{{json .RegistryConfig.Mirrors}}'` on the build engine to discover its current mirror. If that returns an HTTP address such as `http://dockercache:5000/`, provide a trusted HTTPS listener in front of that cache. Give it a DNS name such as `hub-cache.example.net`. Proxy the entire registry API under `/v2/` to the cache and preserve the request path. For example, an existing TLS reverse proxy on the cache host can use this Nginx location:

```nginx
location / {
    proxy_pass http://127.0.0.1:5000;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_buffering off;
}
```

**Writable artifact registry.** On a Linux Docker guest, create a separate directory. The following example uses CNCF Distribution and an Nginx TLS frontend. It permits pulls from the development network and requires authentication for pushes. Restrict inbound HTTPS to that network. This example assumes port 443 is free on the guest. If both endpoints share an existing TLS frontend, add a separate virtual host there and route it to the writable registry. Keep the two stores separate.

```bash
mkdir -p ~/rokorag-registry/{tls,auth}
cd ~/rokorag-registry
# Place the certificate chain and private key for images.example.net in
# tls/fullchain.pem and tls/privkey.pem. Keep the private key restricted.
# On Debian/Ubuntu, htpasswd is supplied by apache2-utils.
# Use -c only for initial creation. Omit it when updating an existing password file.
htpasswd -Bc auth/htpasswd rokorag-builder
```

Save this as `compose.yaml`:

```yaml
services:
  registry:
    image: registry:3
    restart: unless-stopped
    volumes:
      - registry-data:/var/lib/registry
  https:
    image: nginx:stable-alpine
    depends_on: [registry]
    restart: unless-stopped
    ports: ["443:443"]
    volumes:
      - ./registry.conf:/etc/nginx/conf.d/default.conf:ro
      - ./tls:/etc/nginx/registry-tls:ro
      - ./auth:/etc/nginx/registry-auth:ro
volumes:
  registry-data:
```

Save this as `registry.conf`. The upload size limit is disabled for image layers. Disabling request buffering streams pushes to Distribution. A GET also permits HEAD in Nginx.

```nginx
server {
    listen 443 ssl;
    server_name images.example.net;
    ssl_certificate /etc/nginx/registry-tls/fullchain.pem;
    ssl_certificate_key /etc/nginx/registry-tls/privkey.pem;
    client_max_body_size 0;
    location / {
        limit_except GET {
            auth_basic "Registry publisher";
            auth_basic_user_file /etc/nginx/registry-auth/htpasswd;
        }
        proxy_pass http://registry:5000;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_request_buffering off;
        proxy_read_timeout 900s;
    }
}
```

Run `docker compose config`, then `docker compose up -d` and `docker compose ps`. Back up the registry volume and retain the digests for all supported releases. The Hub cache can refetch evicted content. The writable registry may hold the only copy of a development build.

## Configure each workstation

1. Verify DNS and TLS from each machine. Run `curl -i https://hub-cache.example.net/v2/` and `curl -i https://images.example.net/v2/` (use `curl.exe` in PowerShell). Expect HTTP 200 from the example registry. An intentional 401 challenge from a restricted endpoint shows connectivity; it still requires a successful engine pull.
2. For WSLC, import the public root CA into **Local Computer → Trusted Root Certification Authorities** in the Windows VM image before first setup. WSLC mirrors Windows machine and current-user trusted roots when a session starts. If you add the CA later, restart the affected session during a maintenance window. Configure the registry to serve its hostname-valid certificate and any intermediate certificates. A fresh installation or recovery session can then pull directly using the existing registry address overrides. [Microsoft WSLC certificate guidance](https://github.com/microsoft/WSL/issues/40943)
3. On a standalone Linux Docker engine, install the public CA at `/etc/docker/certs.d/HOST[:PORT]/ca.crt`, using the exact authority in the image reference. Configure trust for any separate BuildKit builder as well.
4. On the builder run `docker login images.example.net --username rokorag-builder` and enter the password at the prompt. Run login using the Docker CLI/context selected by the build configuration. The example permits read access for development installers on the restricted network; installers do not need the publisher password.
5. Open the shell that will launch the build or installer. Set these values without a scheme, tag, or digest:

| Variable | Value format | When unset |
| --- | --- | --- |
| ROKORAG_IMAGE_REPOSITORY | writable host[:port]/namespace | production prefix from release configuration |
| ROKORAG_DOCKERHUB_REGISTRY | cache host[:port] | docker.io |
| ROKORAG_GHCR_REGISTRY | optional GHCR cache host[:port] | ghcr.io |
| ROKORAG_QUAY_REGISTRY | optional Quay cache host[:port] | quay.io |

```powershell
$env:ROKORAG_IMAGE_REPOSITORY = 'images.example.net/rokorag'
$env:ROKORAG_DOCKERHUB_REGISTRY = 'hub-cache.example.net'
Get-Item Env:ROKORAG_IMAGE_REPOSITORY, Env:ROKORAG_DOCKERHUB_REGISTRY
```

```bash
export ROKORAG_IMAGE_REPOSITORY=images.example.net/rokorag
export ROKORAG_DOCKERHUB_REGISTRY=hub-cache.example.net
printenv ROKORAG_IMAGE_REPOSITORY ROKORAG_DOCKERHUB_REGISTRY
```

The Docker Hub cache cannot supply images from Quay or GHCR. Leave their overrides unset unless you have dedicated endpoints for those upstreams. A RokoRAG-customized Keycloak image uses Quay for the build input and the writable registry for its built output.

## Verify before compiling

In Bash on the build host, pull this base image used by the dbmate Dockerfile. The explicit `library/` is required for official Docker Hub images. Watch the existing cache container's logs on its host and confirm the requested repository and digest appear.

```bash
base="$ROKORAG_DOCKERHUB_REGISTRY/library/python:3.13-alpine@sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d"
docker pull --platform linux/amd64 "$base"
probe="$ROKORAG_IMAGE_REPOSITORY/rokorag-registry-check:manual-$(date +%s)"
docker tag "$base" "$probe"
docker push "$probe"
docker buildx imagetools inspect "$probe"
```

Copy the `sha256:…` digest from the push. On a different Linux engine run `docker pull --platform linux/amd64 images.example.net/rokorag/rokorag-registry-check@sha256:…`. For an existing WSLC test session use `wslc --session rokorag image pull images.example.net/rokorag/rokorag-registry-check@sha256:…` from the owning Windows account. Supply the full actual digest. For a fresh WSLC installation, Setup performs the pulls in its own session.

From the repository root in the configured PowerShell window run `.\build.ps1 docker-server` for the Linux server TAR or `.\build.ps1 wslc-win -no-sign` for a development Windows installer. The build checks source manifests and pushes a small image to `rokorag-registry-check:preflight` before compiling. The release records immutable image references. A registry override must serve those same digests.

On the development target set the same variables **before first setup**. On Linux launch `bash ./setup.sh` as the login user. The script preserves the source variables when elevating. To clear the two example variables in Bash use `unset ROKORAG_IMAGE_REPOSITORY ROKORAG_DOCKERHUB_REGISTRY`.

On Windows launch the Setup EXE from the configured PowerShell session. For each missing process variable, Setup checks the signed-in user's persisted setting, then the machine setting. A fresh terminal alone will not clear persistent overrides. For a production test, check all three scopes before launching Setup.

To verify a development build on a fresh Windows VM, set the two user variables from a separate terminal while leaving the original PowerShell session open. Confirm the original session has no process overrides with `Get-ChildItem Env:ROKORAG*`, then launch the new Setup EXE from that session. After the deployment starts, inspect the locations recorded for this installation.

```powershell
Get-ChildItem 'HKCU:\Software\Context B\RokoRAG\ImageSources' | Get-ItemProperty
Get-Content "$env:LOCALAPPDATA\RokoRAG\deployments\rokorag\image-sources\*.json"
```

Check that the installer version has the expected repository and cache, and that the deployment JSON contains the same values under `rokorag` and `docker.io`. Verify the development registry serves the Keycloak manifest and Setup reaches **Finish**.

**Retry a failed first install.** Correct the Windows user settings on the installation PC, then click **Retry** in the open wizard. For example, substitute your own development endpoints in these commands.

```powershell
[Environment]::SetEnvironmentVariable('ROKORAG_IMAGE_REPOSITORY', 'images.example.net/rokorag', 'User')
[Environment]::SetEnvironmentVariable('ROKORAG_DOCKERHUB_REGISTRY', 'hub-cache.example.net', 'User')
```

Setup checks for changes to persisted settings at the start of each fresh installation attempt, including after a restart. A changed setting takes precedence over the open wizard's inherited value. Setting `$env:` in a separate PowerShell session only affects that session and its children. The Windows registry entry records the original launch. Check the deployment JSON for the latest attempt. An earlier empty `{}` or incorrect selection can be replaced without editing files. Image digests stay pinned.

Once Setup verifies the Console and activates the release, subsequent starts keep that selection. Upgrades select sources for the incoming manifest independently and preserve reviewed choices during rollback.

| Symptom | What to check |
| --- | --- |
| Unknown host or connection timeout | Resolve the advertised hostname from the engine and the target. Check guest firewall, listener and port. |
| TLS unknown authority or hostname mismatch | Check SAN, certificate chain and engine trust for that exact host and port. |
| Push denied | Log in on the builder and check write permission for the destination namespace, including the preflight repository. |
| Pull denied | Check the target's read access with a digest-qualified pull. |
| Manifest unknown | Compare the exact repository path and digest. Replacing a tag does not restore a deleted manifest. |
| Pull goes to the production registry | For an unfinished Windows install, correct the user settings and retry. Compare the deployment JSON with the expected repository and cache. |
