# Administrator sign-in

Every installation uses Keycloak for administrator sign-in. A standalone installation
uses a local Keycloak account and requires neither Active Directory nor Entra.
Federation is optional. Existing federated installations keep their configuration.

## Server setup

Run the normal server setup command. Once the application services are ready, setup
checks whether administrator sign-in has already been configured.

For a new installation or an upgrade from no-auth, it asks:

```text
Administrator username:
Administrator email:
Temporary administrator password:
Confirm temporary administrator password:
```

Password entry is hidden. Use at least 14 characters. Setup creates the local
administrator through Keycloak and prints the Console URL. Open that URL and select
**Sign in**. At first sign-in Keycloak requires a new password and an
authenticator app; see
[Sign in for the first time](../install/install.md#stage-5-sign-in-for-the-first-time). No setup key or copied authorization code is
needed to create the administrator.

### Realm policy defaults

Fresh installations apply a 14-character minimum password length in both the
`rokorag` and `master` realms, preserving any stricter existing length and all
other password rules. Local password sign-in requires a TOTP authenticator:
six digits, 30-second period, HMAC-SHA1 and one look-around window. Already
enrolled authenticators keep working, and existing enrolled policies are
preserved.

This policy migration runs **once**. Later updates leave administrator
customizations alone. Existing passwords are not forced to change and existing
sessions are not terminated; the length rule is enforced when a password is
created or changed.

Enterprise OIDC sign-in keeps relying on the organization's own MFA policy: no
second local factor is forced on a federated realm. Sign-in through the
Advanced administration broker reuses RokoRAG authentication without an extra
TOTP prompt.

**Brute-force protection and explicit session limits are provisioned** in both
realms: ten failed logins trigger an escalating temporary lockout (15 minutes
growing to a 12-hour maximum, reset after 12 hours without failures) rather than
a permanent lockout, so a locked account cannot be used to deny access to the
installation. Sessions expire after 30 minutes idle and 12 hours total, matching
the Console session contract, including remember-me sessions.

Like the password and TOTP policy, this runs **once**; later updates preserve any
stricter operator choice and never re-apply over a customization.

The one exception is sign-in usability. If the local TOTP branch ends up ahead of
the username and password branch, Keycloak refuses to run the browser flow at all
and every sign-in fails with **HTTP 400** and an error page instead of a login
form. Realm policy and the browser flow are therefore checked on **every**
deployment, not only when a maintenance credential is created or rotated, and a
realm left in that state is repaired even though its policy marker was already
recorded. Nothing else about a migrated realm is re-applied.

Personal connector and citation-browser sign-in use Keycloak clients that the
deployment host provisions. **After changing a connection address in the
Console, rerun server setup on the host** before that connection can sign in
again; Console cannot change Keycloak clients itself.

If you open the Console before account creation finishes, it displays **Finish
server setup**. Complete setup on the server, then refresh the page.

## Repeated setup and upgrades

Subsequent runs preserve configured accounts, passwords, MFA and federation settings.
Installing the three-role model asks you to select an enabled existing account by
username and confirm the displayed account ID. This explicitly grants all three
roles to that account; it does not translate legacy role assignments. Existing
sessions are discarded and everyone must sign in again.
Run this one-time selection interactively without `--yes`.

An interrupted setup can be rerun; a
previously created administrator's password is not reset. Use that account's existing
password even if you entered another password while retrying account creation.

Setup will not elevate an unrelated existing Keycloak user just because its username
matches the requested administrator. Choose a new username in that case. A failed
organizational configuration requires repair in Keycloak instead of automatic
replacement with a standalone account.

Existing no-auth installations must create an administrator during their next setup.
Indexed data, installation settings and Native pairing are retained. If initial
account creation is required, run setup interactively without `--yes`. Unattended
updates do not prompt once the initial Identity administrator grant is recorded.

Recover an existing account through Keycloak's normal administrative recovery
process. Rerunning installation does not reset credentials.

If every human account has been deleted from a local installation, rerun server
setup interactively. Setup checks Keycloak and offers to create a replacement
administrator with all three roles, a temporary password and required MFA. Disabled
users count as existing accounts. Saved federation settings, configured identity
providers or user-federation providers block this local recovery, even if disabled.
An unavailable Keycloak is never treated as an empty realm. Recovery retains
installation settings and Native pairing. If creation is interrupted, rerun setup;
it resumes the recorded account and role grant without replacing its credentials.

The database migration removes the retired setup-key and browser-claim state from
installations that previously used it. Older setup-key instructions no longer apply.

Console sessions expire after 30 minutes without requests or 12 hours in total.
Signing in again starts a new session. Every search must still pass Native's file
permission checks; `MCP_DOCUMENT_AUTHZ_STUB=true` is not supported.

## Application roles

Keycloak owns users and role assignments. Roles are independent and additive:

| Role | Access |
| --- | --- |
| `rokorag-identity-admin` | Full identity-system administration, including the RokoRAG and master realms through Advanced identity settings. |
| `rokorag-pipeline-admin` | Pipeline/models/providers, backups and restore, HTTPS and shared connector configuration. |
| `rokorag-indexing-admin` | File locations, indexing configuration and indexing operations. |
| Any authenticated application user | Dashboard, read-only logs and diagnostics. |

The selected initial administrator receives all three roles. Other assignments are
explicit in Keycloak; the old universal administrator role grants no application
permissions. An Identity administrator can assign these roles and is therefore a
trusted administrator even without pipeline or indexing roles currently assigned.

Console navigation reflects these permissions. The application APIs enforce them
independently. Audit context records the actor but never grants permission. Native
controller authentication and file permissions still apply.

The Dashboard shows two adjacent buttons for Identity administrators:
**Identity management** opens the RokoRAG **Users** list directly, skipping the
realm welcome page. Groups, roles, and identity providers remain accessible from
the navigation;
**Advanced Identity Settings** opens installation-wide configuration in master.
Both use Keycloak's master administration console, selecting different starting
realms rather than separate permission boundaries.
Master delegates authentication to RokoRAG, normally
reusing its SSO session. If another prompt is required, use the same RokoRAG
credentials/MFA or enterprise sign-in. Master stores a subject-linked user record,
not a second password. Keycloak enforces API permissions independently of the
button. Pipeline and Indexing roles do not grant this access.

Setup owns the `rokorag-master-administration` client, the
`rokorag-administrators` broker and its two mappers, and the
`rokorag-advanced-*` authentication flows. It reconciles them on updates without
resetting passwords. Conflicting identities are not linked by email. Browser
administration remains on the LAN-facing origin; master/admin paths are not
allowed through the MCP/Cloudflare tunnel. The broker uses the internal Keycloak
endpoint for token/key retrieval, with the configured LAN issuer validated.

Identity administrators are trusted to control the entire identity system: they
can change authentication and create other administrators. Source-role removal
does not immediately revoke an existing master session. For explicit revocation,
remove the source Identity role (including inherited grants), remove `admin` from
the linked master user, and log out that user's master sessions. Master usernames
are `rokorag.<source subject UUID>`; verify the broker link before changing them.
Independent grants created by that administrator are not automatically removed.

### Host maintenance credential

Setup no longer keeps a permanent Keycloak administrator. Deployment creates a
confidential `rokorag-host-maintenance-<id>` service-account client in the
`master` realm that authenticates with the client-credentials grant only:
interactive login, browser flows and the password grant are disabled for it.
It holds the reviewed realm-management roles on `master-realm` and
`rokorag-realm`, and deliberately not `impersonation`; realm creation is
verified to be refused. It is still highly privileged — it can change identity
configuration — so treat it accordingly.

The secret lives only in the deployment's root-owned private state directory,
`/var/lib/rokorag/installations/<stack>/identity-maintenance/state.json`
(directory mode `0700`, file mode `0600`). **Host disk encryption is the control
that protects it against offline disk access**; a reader with root on an
unencrypted host can read it. It is never placed in Console settings, logs,
diagnostics, release artifacts, application backup exports or long-running
containers. Privileged identity setup, policy updates, audit verification,
ingress address changes and recovery each run in a short-lived maintenance
container built from the existing application image, and the credential is
supplied on standard input.

Console receives no administrator credential at all. If a Console code path
tries to use one it fails closed with "Identity maintenance requires the
deployment host."

### Bootstrap retirement

The installation's bootstrap administrator is retired once a real person has
proven they can sign in:

1. Setup records the bootstrap account by its exact master user ID and the
   selected human administrator by subject ID.
2. After that administrator completes a fresh, verified sign-in, Console records
   retirement eligibility. For local accounts, retirement also waits until the
   password-change requirement and TOTP enrollment are complete.
3. A root-owned systemd timer checks for pending retirement every 30 seconds, so
   retirement finishes even after the installer has exited. The timer runs one
   fixed command and accepts no arbitrary Keycloak input.
4. Before deleting anything, the maintenance job independently re-verifies the
   human administrator's enabled status, Identity administrator role, broker
   configuration and working host-maintenance access.
5. The bootstrap account is disabled, its sessions are terminated, it is deleted,
   and its absence is confirmed by re-reading it. Only then is the bootstrap
   password checked to make sure it can no longer obtain tokens, and only then is
   the `admin-cli` password grant disabled.

Retirement progress is persisted, so interruption and retries are safe. An
incomplete retirement is reported without blocking an otherwise successful human
sign-in, and a deleted account is never recreated. An ambiguous account identity
stops retirement with a diagnostic instead of guessing. After verified cleanup the
timer is disabled and the obsolete Swarm secret is removed; later deployments do
not recreate it.

### Credential rotation, revocation and recovery

All lifecycle commands run on the deployment host under the existing
`identity-recovery` entry point and never print the secret:

```text
scripts/deploy.py identity-recovery --config PATH --status
scripts/deploy.py identity-recovery --config PATH --rotate
scripts/deploy.py identity-recovery --config PATH --revoke
```

`--status` reports the active generation, credential age in days, retirement
evidence and any pending cleanup. Deployment rotates the credential
automatically once it is at least 90 days old; age alone never expires it, so an
idle installation keeps working. Rotate immediately after suspected exposure.

Rotation creates a replacement client with the same verified permissions,
persists its credential, authenticates and re-checks required access, switches
the host reference atomically, and only then disables and deletes the old
client. Stages are persisted, so an interrupted rotation resumes, and the last
verified working credential is never deleted before the replacement is usable.
Outstanding cleanup must finish before another rotation starts. A failed cleanup
retains its generation record and stops rotation for a later retry.

`--revoke` disables the active maintenance client **and** any pending or retiring
generation, and removes their stored secrets. Automated identity maintenance then
reports as unavailable until host recovery restores access; human sign-in keeps
working.
Revocation authenticates with the active credential, removes retiring and pending
clients first, and deletes the active client last. Each completed deletion is
persisted. If active authentication is unavailable, use offline recovery; unresolved
generations remain recorded rather than reporting successful revocation.

Local authentication policy migration version 2 repairs the earlier enterprise-mode
omission: local password users in both realms require TOTP even when enterprise
OIDC is enabled. The enterprise/broker branch is preserved. Existing password,
OTP credential and session policies are preserved during this corrective migration.

Offline recovery remains available if the host credential is lost or invalid:
`identity-recovery --offline` stops Keycloak, creates temporary access with a
disposable Swarm job and secret, uses it to create a replacement maintenance
identity, repairs the broker, and removes the temporary access afterwards.

### Host-side Advanced sign-in recovery

On the deployment host, run `scripts/deploy.py identity-recovery --config PATH`
using the normal deployment Python environment. Confirm the interactive prompt.
This repairs the broker through the host maintenance credential and preserves
human accounts, passwords, roles, and federation settings.

If the maintenance credential is unavailable, add `--offline`. This is a
single-node recovery operation: it stops Keycloak, creates a temporary service
administrator using a disposable Swarm job and secret, restarts Keycloak,
repairs the broker, and deletes temporary access. Sign-in is unavailable during
the stop/start. Run it on the Docker node hosting Console. It requires a working
database, Console container, deployment image, and Docker manager access. It is
not a database-disaster-recovery command or a reset of a user's password/MFA.

If an offline repair fails after creating temporary access, the command
identifies the temporary client to remove after recovery. Do not leave recovery
clients in master. The broker is not needed for host recovery.

Access tokens contain the application API audience and realm roles. Console retains
an opaque secure browser cookie and stores refresh credentials server-side in the
existing protected database. These credentials are sensitive; session storage is
no longer hash-only. They must never enter logs, exports of diagnostics or browser
storage. Concurrent requests serialize refresh for each session.

Console authorization expires after at most 60 seconds and is refreshed before further
requests. Role removal, disabled accounts and session revocation known to Keycloak
therefore take effect within that window. When refresh is due and Keycloak cannot
be reached, access fails closed with a temporary verification error. Existing
background jobs are not cancelled by later role changes.

Federation maps upstream groups/claims to these same roles at sign-in. Changes in
the upstream directory are not automatically visible until the next federated
sign-in unless that provider supplies its own synchronization.

SigNoz and the gateway dashboard use Console session verification. SigNoz's
impersonated internal account is behind an explicit read-route/method allowlist;
ordinary users cannot write configuration. Approved configuration writes require
Pipeline Admin and a matching browser Origin. Unknown routes deny access. Recheck
the allowlist when upgrading the pinned SigNoz image. Direct tool ports must not
be exposed outside the protected gateway.

Setup records the selected account and completion of the initial grant. Interrupted
grants resume for that account; repeated setup does not restore roles deliberately
removed afterward or recreate a deleted account. Account recovery remains a
separate administrative procedure.

## Connector migration status

Personal connector and citation browser sign-in are implemented. See
[Personal sign-in](chat-clients/personal-sign-in.md) for current behavior and
remaining acceptance checks.

## Validation

Ordinary regressions run with the normal suite. The identity workflow has two
additional opt-in checks, both of which create and destroy their own resources
and never touch a running stack:

```text
# Isolated Keycloak: permission scope, brokered sign-in without duplicate MFA,
# revocation behaviour and the offline recovery path.
python -m tests.keycloak_advanced_lab

# Disposable single-node Swarm: the real host maintenance jobs against a real
# Keycloak service and PostgreSQL, including bootstrap retirement.
ROKORAG_ACCEPTANCE_CONSOLE_IMAGE=<image containing console/services> \
ROKORAG_ACCEPTANCE_KEYCLOAK_IMAGE=<the repository keycloak image> \
python -m tests.swarm_identity_acceptance
```

Both images are the ones the deployment build produces (`scripts/deploy.py
update` builds locally built images; `--rebuild` forces it). The console image
needs the npm CSS stage, so use the tag that build produced rather than building
`deployment/Dockerfile.console` by hand on a host without npm.

The Swarm check requires an active single-node Swarm and locally built images,
and prints one JSON line per check with no credential, token or password. The
Keycloak image must be the repository's, because only that image expands the
`@@SECRET:@@` environment mapping; the upstream image rejects a bootstrap
username without a literal password.
