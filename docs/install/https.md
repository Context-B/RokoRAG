<!-- doc: id=install.https; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-25 -->

# HTTPS and certificates

Every RokoRAG browser interface is served over HTTPS on port 443, from one
hostname chosen during server setup. The addresses are derived from it:

| Interface | Example address |
| --- | --- |
| Console and models | `https://rokorag.example.com/` |
| Identity and sign-in | `https://rokorag.example.com/identity/` |
| Logs and monitoring | `https://rokorag.example.com/logs/` |
| Gateway dashboard, if enabled | `https://rokorag.example.com/gateway/dashboard/` |
| Direct MCP, if enabled | `https://rokorag.example.com/mcp` |

The hostname must resolve from client computers, from the Linux host and from
its containers. Native's own connections, the database and Cloudflare tunnel
connections are separate and do not use this certificate.

## First setup

### Windows (WSL Containers)

Choose **Advanced Setup**. On the secure address page choose **Use Let's Encrypt
(Cloudflare DNS)…**. Enter the Console hostname, an ACME contact email, and a
Cloudflare API token scoped to that hostname's zone with **Zone Read** and
**DNS Edit**. The hostname must resolve to the Windows PC for Setup and Console
users. A LAN address is fine. The public DNS zone must be reachable by
Let's Encrypt for TXT validation.

Traefik creates and cleans up the challenge TXT record and automatically serves
renewed certificates. Inbound port 80 and a Cloudflare Tunnel are unnecessary.
Keep the token valid for renewals. To enable this on an existing installation or
replace the token, use **RokoRAG Setup → Change settings → Advanced HTTPS
settings → Let's Encrypt (Cloudflare DNS)…**. A running installation checks the
candidate certificate before restarting. Setup checks Windows trust and the
served hostname before reporting success.

### Linux

Server setup configures HTTPS before it starts any application interface; there
is no unencrypted setup page. After **Public hostname or IP address**, setup asks:

```text
How should RokoRAG obtain its HTTPS certificate?
  1) ACME
  2) Provide my own certificate
  3) Generate a certificate for me (non-production)
Selection:
```

**1) ACME** obtains and renews a certificate automatically, for example from
Let's Encrypt. Enter an email address, then choose the validation method:

- **HTTP** needs a fully qualified public DNS name and inbound port 80. Port 80
  answers certificate challenges only; it never serves the application or
  redirects.
- **Cloudflare DNS** needs a Cloudflare API token with Zone DNS Edit and Zone Read
  for the zone. It needs no Cloudflare tunnel and no inbound access. The token is
  entered without echo.

**2) Provide my own certificate:** choose PEM (full certificate chain plus
private key) or PFX, and enter the file paths. Enter a password if the files
have one; it is not kept. For a private certificate authority, also give its
PEM trust bundle. The certificate must cover the hostname and be valid for
server use.

**3) Generate a certificate for me (non-production):** enter the certificate
lifetime in days (Enter for 365; 1 to 36500). Setup creates a server certificate
signed by an installation-specific local certificate authority (CA), and prints
the location of the CA's public certificate, `local-ca.pem`. Every computer that
opens the Console must trust it; see
[Trust a generated certificate](#trust-a-generated-certificate-on-a-workstation).
Generated certificates do not renew themselves: replace them before they expire.

Setup validates the certificate and hostname before deploying anything. If
validation fails, setup stops without enabling HTTP.

## Trust a generated certificate on a workstation

Do this on every computer that opens the Console or runs a local chat client,
when the server uses a generated certificate.

1. **Linux host:** copy the public CA certificate to your home folder:
   `sudo install -m 644 /var/lib/rokorag/installations/rokorag/ingress/local-ca.pem ~/local-ca.pem`.
2. **Workstation:** copy `local-ca.pem` from the Linux host, for example with
   `scp`. Copy only this file: the CA's private key stays on the server.
3. **Workstation (Windows):** in PowerShell opened with **Run as administrator**,
   run `certutil -addstore -f Root .\local-ca.pem`.
   - You should see: a message that the certificate was added to the store.
   - Without administrator rights, run `certutil -user -addstore Root .\local-ca.pem`
     instead; it applies to your Windows account only.
4. **Workstation:** close every browser window, then open the Console address.
   - Some browsers, for example Firefox, keep their own list of trusted
     certificate authorities. Import `local-ca.pem` in that browser's certificate
     settings too.

**Checkpoint:** the Console opens with no certificate warning.

Never bypass a certificate warning instead. If the local CA is ever replaced,
repeat these steps with the new `local-ca.pem`.

## Change the hostname or certificate

On WSLC, use the [Windows certificate settings](#windows-wsl-containers).
On Linux, use the Console for routine changes. You need the Pipeline administrator role.

1. **Console:** on the Dashboard, select **HTTPS and certificates**.
2. Under **Certificate configuration**, set **Hostname or IP address** and
   **Certificate provisioning**, fill in the fields for that method, and select
   **Save pending configuration**.
   - For a generated certificate, leave **Replace the local CA** unchecked to keep
     the existing local CA. If you check it, every computer must trust the new
     `local-ca.pem`.
3. Under **Validate and apply**, select **Validate configuration**, then select
   **Refresh status** until validation finishes. ACME validation can take five
   minutes.
   - You should see: **Apply HTTPS changes** become available, and the proposed
     addresses listed.
4. Check **Apply these addresses**, then select **Apply HTTPS changes**. Web
   access may stop briefly, and you may need to sign in again.

**Checkpoint:** the Console opens at the new address with no certificate warning.

After changing the hostname:

- **Linux host:** run server setup again (`sudo ./setup.sh` from the release
  folder) so chat connections and browser sign-in work at the new address.
- **Local chat clients:** repeat their setup and install a fresh download; see
  [Claude Desktop](../configure/chat-clients/claude-local.md#updates-and-repair).

You can also change HTTPS during server setup: answer **y** to
**Change HTTPS/SSL settings? [y/N]**. If you answered **y** by mistake, choose
**C) Cancel - keep current HTTPS configuration** at the certificate menu. Pressing
Enter keeps the saved settings and certificates. Unattended setup (`--yes`)
requires valid saved HTTPS settings.

## Command-line management

Run these on the Linux host from the extracted release folder. Add `--config`
for a non-default settings file.

```sh
sudo .venv/bin/python scripts/deploy.py https configure --hostname rokorag.example.com --mode generated --validity-days 365
sudo .venv/bin/python scripts/deploy.py https validate
sudo .venv/bin/python scripts/deploy.py https apply
```

- **Your own certificate:** `--mode manual --certificate /secure/fullchain.pem --key /secure/private-key.pem`,
  or `--pfx /secure/server.pfx`. Add `--trust` for a private CA. A PFX file, or a
  key given with `--encrypted-key`, prompts for its password.
- **ACME:** `--mode acme --email administrator@example.com --challenge http`, or
  `--challenge cloudflare`, which prompts for the token or reads it with
  `--dns-token-file`.
- **Generated:** `--replace-ca` explicitly replaces the local CA.

Never put passwords or tokens on the command line. ACME `--staging` tests
issuance but cannot be applied; configure again without it before applying. If an
active HTTP validation already uses port 80, use DNS validation for staging or
account changes. Commands wait for completion; `--no-wait` queues the operation
and returns.

## Status and recovery

```sh
sudo .venv/bin/python scripts/deploy.py https status
sudo .venv/bin/python scripts/deploy.py https recover
sudo journalctl -u rokorag-ingress-rokorag.service
```

`status` shows expiry warnings and detected ACME failures. A failed validation
leaves the active HTTPS configuration unchanged. Console and command-line
replacements restore the previous HTTPS configuration when possible; they never
fall back to HTTP. `recover` needs a previous HTTPS configuration and an existing
deployment. If the first setup was interrupted, fix the reported problem and run
setup again.

## Backing up HTTPS state

HTTPS state lives in `/var/lib/rokorag/installations/rokorag/ingress`, outside
the release folders. Back it up with the installation settings and restrict
access: it contains private keys, DNS credentials and ACME account keys. For a
consistent ACME backup, stop the HTTPS management service and Traefik first, and
never let two processes write ACME storage at once.
