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
Administrator password:
Confirm administrator password:
```

Password entry is hidden. Use at least 14 characters. Setup creates the local
administrator through Keycloak and prints the Console URL. Open that URL and select
**Sign in**. Keycloak retains the existing first-login password-change and
authenticator-app MFA requirements. No setup key or copied authorization code is
needed to create the administrator.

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

### Host-side Advanced sign-in recovery

On the deployment host, run `scripts/deploy.py identity-recovery --config PATH`
using the normal deployment Python environment. Confirm the interactive prompt.
This repairs the broker with the existing setup credentials and preserves human
accounts, passwords, roles, and federation settings.

If setup credentials are unavailable, add `--offline`. This is a single-node
recovery operation: it stops Keycloak, creates a temporary service administrator
using a disposable Swarm job and secret, restarts Keycloak, repairs the broker,
and deletes temporary access. Sign-in is unavailable during the stop/start.
Run it on the Docker node hosting Console. It requires a working database,
Console container, deployment image, and Docker manager access. It is not a
database-disaster-recovery command or a reset of a user's password/MFA.

If an offline repair fails after creating temporary access, the command identifies
the temporary client to remove after recovery. Do not leave recovery clients in
master. The broker is not needed for host recovery. Runtime use of the existing
bootstrap credential remains separate IDP-2 work.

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
[Personal sign-in](PERSONAL_CHAT_AUTHORIZATION.md) for current behavior and
remaining acceptance checks.
