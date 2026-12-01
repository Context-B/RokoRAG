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

On **Windows WSLC**, a sole local Identity administrator who lost their phone,
forgot their password, or lost both can use **RokoRAG Control → Recover administrator sign-in…**
on the host. Windows administrator approval is required. Follow the
[Windows recovery steps](../../server/deployment/windows-installer/README.md#recover-administrator-sign-in).

On Linux, recover an existing account through Keycloak's normal administrative recovery
process. Rerunning installation does not reset credentials.

If every human account has been deleted from a local installation, rerun server
setup interactively. Setup checks Keycloak and offers to create a replacement
administrator with all three roles, a temporary password and required MFA. Disabled
users count as existing accounts. Saved federation settings, configured identity
providers or user-federation providers block this local recovery, even if disabled.
An unavailable Keycloak is never treated as an empty realm. Recovery retains
installation settings and Native pairing. If creation is interrupted, rerun setup;
it resumes the recorded account and role grant without replacing its credentials.
See [Create a replacement administrator](../operate/identity-maintenance.md#create-a-replacement-administrator).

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

### Identity maintenance

Setup changes Keycloak through a host maintenance credential kept only on the
Linux host; the Console has none. Checking, rotating and revoking it, retiring
the setup account, and recovering Advanced sign-in are described in
[Identity maintenance and sign-in recovery](../operate/identity-maintenance.md).

Local authentication policy migration version 2 repairs an earlier enterprise-mode
omission: local password users in both realms require TOTP even when enterprise
OIDC is enabled. The enterprise/broker branch is preserved. Existing password,
OTP credential and session policies are preserved during this corrective migration.

## Sessions and access checks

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

