# HTTPS and certificates

Public service addresses are generated centrally from the saved HTTPS hostname.
Use **Console > HTTPS and certificates** to view current addresses, preview proposed
addresses and apply changes. Do not maintain separate service URL environment
variables: deployment supplies those automatically. Older duplicated URL settings
are ignored for managed HTTPS and removed when settings are saved. Explicit identity
and Cloudflare connector origins remain separate from the server hostname.

Server setup configures HTTPS before publishing application interfaces. The hostname
must resolve from client machines, the Docker host, and its containers.

| Interface | Example address |
| --- | --- |
| Console and models | `https://rokorag.example.com/` |
| Identity and sign-in | `https://rokorag.example.com/identity/` |
| Logs and monitoring | `https://rokorag.example.com/logs/` |
| Gateway dashboard, if enabled | `https://rokorag.example.com/gateway/dashboard/` |
| Direct MCP, if enabled | `https://rokorag.example.com/mcp` |

Existing sign-in and role restrictions remain. Browser interfaces use port 443
instead of individual host ports. Native transports, databases, telemetry ingestion,
and existing Claude Cloudflare tunnels are separate.

To enable the MCP endpoint and approve client callbacks, follow
[Connect a client directly over HTTPS](../configure/chat-clients/direct-https.md).

## First setup

Run normal Linux server setup. After the hostname or IP prompt, setup asks:

```text
How should RokoRAG obtain its HTTPS certificate?
  1) ACME
  2) Provide my own certificate
  3) Generate a certificate for me (non-production)
Selection:
```

**ACME:** supply an email and select HTTP or Cloudflare DNS validation. HTTP requires
a fully qualified public DNS hostname and inbound port 80. That port serves only
certificate challenges, never application pages or HTTP redirects. Cloudflare DNS
requires a scoped token with Zone DNS Edit and Zone Read for the zone; it does not
require a Cloudflare tunnel or public inbound access. Tokens are prompted without
echo. ACME certificates renew automatically.

**Provide my own certificate:** select PEM or PFX and enter file paths. PEM requires
the full certificate chain and matching private key. Supply any password at the hidden
prompt, and a PEM trust bundle for a private CA. The certificate must cover the chosen
hostname or IP and be valid for server use. Passwords are not retained.

**Generate a certificate for me (non-production):** setup asks:

```text
Certificate validity in days [365]:
```

Press Enter for 365 days, or enter a whole number from 1 to 36500. Setup generates a
server certificate for the hostname or IP, signed by an installation-specific local
CA. A new CA lasts one year longer than the requested server certificate. There is
no separate CA lifetime question.

Setup prints the location of `local-ca.pem`. Copy **only this public certificate** to
client machines and install it in their trusted root store through device-management
tools or the OS certificate UI. On Windows, import it into Trusted Root Certification
Authorities for the intended user or computer. Some browsers have their own trust
store; configure those separately. Do not bypass certificate verification. Affected
RokoRAG clients receive the CA trust bundle automatically.

The private CA key stays on the server, outside the directory mounted in Traefik.
Generated certificates do not renew automatically: replace them through setup or
HTTPS settings before expiry. Replacements reuse the CA when its lifetime allows.
If a new CA is required, setup asks for confirmation because client machines must
trust the replacement CA.

Validation finishes before application services are deployed. A failure stops setup
without enabling HTTP. Initial configuration uses server setup; there is no HTTP
bootstrap Console.

## Subsequent setup runs

Setup shows the saved hostname, certificate method and expiry, then asks:

```text
Change HTTPS/SSL settings? [y/N]:
```

If you answer **Y** by mistake, select **C) Cancel - keep current HTTPS configuration**
at the certificate-method menu. Setup discards the hostname entered during this change,
checks the saved HTTPS configuration and continues using it. This option appears only
when HTTPS is already configured; a saved configuration that needs repair still stops setup.

Enter or **N** preserves certificates, keys and credentials without repeating their
questions. Setup still checks validity and hostname coverage. If repair is needed,
rerun setup and answer **Y**. Answer **Y** also to change the hostname. Existing HTTP
installations must select a certificate method on their next setup. Unattended setup
requires valid saved HTTPS settings.

## Console and CLI management

Open **Console → HTTPS and certificates** over HTTPS. Choose the method, fill in its
fields, and click **Save pending configuration**. Click **Validate configuration**,
then refresh status. Review the proposed addresses, check the confirmation, and click
**Apply HTTPS changes**. A hostname change may briefly interrupt sign-in.

Leave **Replace the local CA** unchecked to reuse trust. Selecting it explicitly
permits replacement and requires installing the new public CA on client machines.

The CLI runs from the extracted Linux bundle root (or `server` in a source checkout) on the Linux Docker host. Supply
`--config` for non-default settings. For an existing HTTPS installation:

```sh
sudo .venv/bin/python scripts/deploy.py https configure \
  --hostname rokorag.example.com --mode generated --validity-days 365
sudo .venv/bin/python scripts/deploy.py https validate
sudo .venv/bin/python scripts/deploy.py https apply
```

Manual mode uses `--mode manual --certificate /secure/fullchain.pem --key
/secure/private-key.pem`, or `--pfx /secure/server.pfx`. Add `--trust` for a private CA.
PFX prompts for a password; `--encrypted-key` prompts for a PEM password. ACME uses
`--mode acme --email administrator@example.com --challenge http`, or
`--challenge cloudflare` (token prompted, or loaded with `--dns-token-file`). Never
supply password or token values as command-line arguments. Generated mode supports
`--replace-ca` to explicitly replace client trust.

ACME `--staging` tests issuance but cannot activate application HTTPS. Configure again
without it before applying. If an active HTTP resolver owns port 80, use DNS for
staging or account changes. Validation can take five minutes. Commands wait by default;
`--no-wait` queues the operation and returns.

## Status, recovery, and backups

```sh
sudo .venv/bin/python scripts/deploy.py https status
sudo .venv/bin/python scripts/deploy.py https recover
sudo journalctl -u rokorag-ingress-rokorag.service
```

Status shows expiry warnings and detected ACME failures. Check Traefik logs for
issuance or renewal details. Failed validation leaves active HTTPS unchanged.
Console/CLI replacement attempts restore the previous HTTPS revision when possible;
they never restore HTTP. Recovery requires a previous HTTPS revision and an existing
application deployment. For interrupted first setup, fix the reported problem and
rerun setup.

State lives under `/var/lib/rokorag/installations/<stack>/ingress`, outside releases.
Back it up together with installation settings using restricted access: it contains
private keys, DNS credentials and ACME account keys. Stop the management service and
Traefik for a consistent ACME backup. Never use concurrent writers for ACME storage.

Automated checks cover generated/imported certificates, lifetimes, trust, setup choices
and routing. Isolated Traefik checks cover TLS and certificate reloads; Pebble checks
cover ACME issuance and renewal. Customer acceptance still needs their DNS, client
trust installation, public ACME provider, and complete sign-in.
