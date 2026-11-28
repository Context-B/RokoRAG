<!-- doc: id=operate.native-pairing; audience=administrator; applies_to=protocol 3; reviewed=2026-11-26 -->
# Native pairing

The Linux application can use Windows Native only after the two are paired. You
pair them once during installation by creating a pairing code on Windows and
pasting it into Linux setup. Native accepts one paired application at a time.

Pairing again, changing the Native address and disconnecting never delete
indexed data, watched folders, chat settings or Docker volumes.

## Which task do I need?

<!-- assistant: ask what happened before choosing a task. Do not suggest pairing again for an ordinary connection failure: check the address, firewall and that Native is running first. -->

| What happened | Task |
| --- | --- |
| The pairing code expired or was lost during installation | [Create a new pairing code](#create-a-new-pairing-code) |
| The Windows host's name or IP address changed, and Native was not reinstalled | [Change the Native address](#change-the-native-address) |
| Native was reinstalled or its identity was lost, the Linux host was rebuilt, setup says the credentials were rejected, or you think the pairing key was exposed | [Pair again](#pair-again) |
| The Linux application must stop using Native | [Disconnect the Linux application](#disconnect-the-linux-application) |

## Create a new pairing code

**Before you start, check:**

- You can sign in to the Windows Native host as an administrator.
- The Native service is running (**RokoRAG Native Agent** in **Services**).

1. **Windows Native host:** open PowerShell with **Run as administrator**.
2. Run `& 'C:\Program Files\RokoRAG\scripts\create-pairing-code.ps1'`.
   - You should see: "Docker will connect to Native at: …".
   - If you see "Could not identify one local Native management listener":
     Native is not running. Start it with `start.ps1` in
     `C:\Program Files\RokoRAG`, then run the command again.
3. Check the address. The Linux host must be able to reach it. Answer
   **Use this address? [Y/n]** with **Y**, or **n** to enter another, for
   example `https://winhost.example.com:7446`.
4. If you see "Native is already paired": answer
   **Authorize replacement? [y/N]** with **y**. The current pairing keeps
   working until Linux uses the new code.
   - You should see: a **Copy Native pairing code** window.
5. Select **Copy code**, and paste the code into Linux setup within 30 minutes.
   Treat it like a password: do not email it or paste it into a chat.

**Checkpoint:** the window says "Copied. Paste into Linux setup."

Creating a code changes nothing by itself. Only the latest code works; creating
another makes earlier unused codes invalid.

## Change the Native address

Use this when the same Native installation is now reached at a different name or
IP address. The pairing is kept; no pairing code is needed.

**Before you start, check:**

- Native was not reinstalled. If it was, [pair again](#pair-again) instead.
- From the Linux host, the new name resolves and ports 7444 and 7446 are open.
  Use a name in DNS or an IP address: containers do not read the Linux host's
  `/etc/hosts`.

1. **Linux host:** run `grep '^root=' /opt/rokorag/start.sh`.
   - You should see: a line such as `root=/opt/rokorag/runtime-1a2b3c…`. This
     folder is the maintenance runtime.
2. Go to that folder, for example `cd /opt/rokorag/runtime-1a2b3c…`.
3. Run, with your new address:

   ```bash
   sudo .venv/bin/python -m scripts.maintain \
     --config /var/lib/rokorag/installations/rokorag/settings.json \
     --native-endpoint https://new-host-or-ip:7446
   ```

   - You should see: the command finish without "Native maintenance failed".
   - If you see "Cannot connect to Native at …": the new address cannot be
     reached. Check DNS, routing and the Windows firewall, then run it again.
   - If you see "Native identity saved; application remains stopped": see
     [If the installation was stopped](#if-the-installation-was-stopped).

**Checkpoint:** search in a chat client returns results again.

If you are already running `sudo ./setup.sh` from a release folder, you can
choose **2. Change Native hostname/IP** instead when setup shows the Native
server and pairing status.

## Pair again

Pairing again replaces the Linux application's Native credentials. Application
data, watched folders and chat settings are kept. Chat clients may need to sign
in again.

**Before you start, check:**

- You can open an administrator PowerShell on the Windows Native host and a
  terminal with `sudo` on the Linux host, at the same time.
- The Native service is running.

### Stage 1: Start pairing on Linux

1. **Linux host:** run `grep '^root=' /opt/rokorag/start.sh` and go to the
   folder it shows, for example `cd /opt/rokorag/runtime-1a2b3c…`.
2. Run:

   ```bash
   sudo .venv/bin/python -m scripts.maintain \
     --config /var/lib/rokorag/installations/rokorag/settings.json --pair-again
   ```

   - You should see: "Pair this installation again. Application data and
     database credentials are preserved." and then
     **Paste the Native pairing code (input hidden)**.
3. Leave this terminal waiting.

**Checkpoint:** Linux is waiting for a pairing code.

### Stage 2: Create the code on Windows

4. **Windows Native host:** follow
   [Create a new pairing code](#create-a-new-pairing-code). Answer **y** when
   asked to authorize replacement.

**Checkpoint:** you have copied a code beginning `rokorag-pair:v3:`.

### Stage 3: Finish on Linux

5. **Linux host:** paste the code at the waiting prompt and press Enter. Nothing
   appears while you paste.
   - You should see: the command finish without "Native maintenance failed".
   - If you see "Native identity saved; application remains stopped": see
     [If the installation was stopped](#if-the-installation-was-stopped).
   - If you see "Saved authorization was rejected": the code was old or a newer
     one was created. Create another code and paste it.
   - If you see "Replacement authorization is for a different Native identity":
     the code came from a different Native installation. Create the code on the
     Windows host this installation should use.

**Checkpoint:** search in a chat client returns results. The old pairing stopped
working when the new one was accepted.

If you are already running `sudo ./setup.sh` from a release folder, you can
choose **3. Enter a new pairing code** instead, then type **Y** at
**Replace the saved pairing?**.

## Disconnect the Linux application

This stops the Linux application using Native immediately. Indexed data and
Docker volumes are kept. Reconnecting needs [pairing again](#pair-again).

1. **Windows Native host:** open PowerShell with **Run as administrator**.
2. Run `& 'C:\Program Files\RokoRAG\scripts\deregister-application.ps1'`.
   - You should see: "Selected application: …".
   - If you see "No active Docker applications are paired": there is nothing to
     disconnect.
3. Answer **Are you sure you want to deregister this application? [y/N]** with
   **y**.

**Checkpoint:** "Application deregistered."

## If the installation was stopped

If the installation was stopped with `stop.sh`, pairing again or changing the
address saves the new details but leaves it stopped. `start.sh` would start it
with the old details, so apply them with an update instead:

1. **Linux host:** in the maintenance runtime folder, run:

   ```bash
   sudo .venv/bin/python -m scripts.deploy update \
     --config /var/lib/rokorag/installations/rokorag/settings.json
   ```

**Checkpoint:** the update finishes and search in a chat client returns results.

## If setup cannot connect to Native

When `sudo ./setup.sh` cannot reach Native, it shows the saved address and
pairing status and offers **1. Verify connection / retry**, **2. Change Native
hostname/IP**, **3. Enter a new pairing code** and **4. Stop setup**.

- For name, routing or firewall problems, fix them and choose **1**, or choose
  **2** if the address changed.
- Choose **3** only if Native rejected the credentials or was reinstalled.
- **4** stops setup and keeps saved settings. Earlier setup steps are not
  repeated when you run it again.

Setup and maintenance never replace the pairing on their own after a connection
failure. Do not delete indexed data or the identity folder to repair pairing.

## How pairing works

### What is paired

The whole Linux application is one paired client of Native. Only one container,
`native-gateway`, holds its Native certificate and private key while running.
Other trusted services reach Native through it at `native-gateway:7445` on a
private Docker network. The gateway publishes no host ports. It connects to
Native over mutual TLS: TCP 7444 for gRPC and 7446 for HTTPS. Root-owned setup
and maintenance on the Linux host keep the same key in
`/var/lib/rokorag/installations/rokorag/identity/`.

The gateway forwards only the application's known operations; pairing
administration and other paths return 403. Native checks the pairing on every
request. Signing in to a chat client and Windows file permissions are separate
checks: being paired does not let anyone read arbitrary Windows files.

Docling, FastEmbed and audio services are not on the gateway's network, and setup
checks which services are. This does not mean all document parsing is sandboxed:
the trusted indexing worker still parses some formats.

### What a compromised component could do

The whole application is the security boundary. This keeps pairing, renewal and
recovery simple, but there is no containment between trusted services:

- A compromised trusted component with gateway access has application access to
  Native.
- A compromised gateway or Docker administrator can use the application
  credential.
- AI provider API keys are stored in Windows Credential Manager under the Native
  service account. Each is tied to its purpose, ID and exact endpoint. Any
  trusted component can ask Native to store, check or return a key for a known
  ID and endpoint; these identifiers are not secrets. Once returned, Native cannot
  control where the key is sent.

### Codes, replacement and revocation

A pairing code begins `rokorag-pair:v3:` and expires after 30 minutes. It
contains the Native address, a fingerprint of Native's root certificate and a
one-time authorization. Linux checks the fingerprint and Native's TLS name before
sending the authorization.

A code created while a pairing exists records which pairing it may replace. When
Linux enrolls with it, Native switches to the new pairing and revokes the old one
in one step. A stale code cannot replace a later pairing, and a used code cannot
restore a revoked one. Retrying after a lost response reuses the same key and
authorization.

Disconnecting revokes the pairing at once and ends active sessions. Replacing a
pairing ends old chat sessions but keeps their settings; the configuration worker
reapplies saved settings using the new pairing.

### Certificate renewal

The hourly `rokorag-maintain-rokorag.timer` on the Linux host renews the
application certificate with the same key and updates only the gateway. Renewal
needs no pairing code. Revoked applications cannot renew. Interrupted updates are
safe to retry. A stopped installation stays stopped: maintenance waits until it is
started.

Native keeps its root, issuer and serving keys as non-exportable Windows keys.
Renewing certificates does not change the root fingerprint. If Native's identity
is lost, an administrator must pair again; Native never silently creates a new
one.

### Diagnostics

The connection check prints the endpoint, TLS name, resolved addresses and the
reason for a failure. Gateway logs show the upstream address, status and TLS
failure reason, without URLs, headers, tokens or request bodies. Setup fails if
configuration cannot be synchronised, even if every process is running.

For the protocol, the files on each host and the renewal sequence, see
[Native trust and enrollment](../reference/native-protocol/enrollment.md).
