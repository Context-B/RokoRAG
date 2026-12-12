<!-- doc: id=operate.identity-maintenance; audience=administrator; applies_to=Linux host; reviewed=2026-11-26 -->
# Identity maintenance and sign-in recovery

For a Windows WSL Containers installation, open **RokoRAG Control → Help → Recover administrator sign-in** on the Windows host. The guide is available even when the Console is stopped.

Setup and updates change Keycloak, the sign-in service, using a host maintenance
credential kept on the Linux host. This page covers checking, rotating and
revoking that credential, and recovering sign-in when something goes wrong.

People's own passwords and authenticators are managed in Keycloak, as described
in [Administrator sign-in](../configure/administrator-sign-in.md). Nothing on this
page resets a person's password or authenticator.

## Which task do I need?

<!-- assistant: ask what the user sees before choosing a task. Offline recovery stops sign-in for everyone while it runs: say so and get explicit confirmation first. Never ask for passwords or the credential; the commands never print it. -->

| What happened | Task |
| --- | --- |
| You want to know whether identity maintenance is healthy | [Check identity maintenance](#check-identity-maintenance) |
| The Linux host's private files may have been exposed, or you want a fresh credential | [Rotate the maintenance credential](#rotate-the-maintenance-credential) |
| You must stop all automated identity changes now | [Revoke the maintenance credential](#revoke-the-maintenance-credential) |
| **Advanced Identity Settings** no longer signs you in | [Repair Advanced sign-in](#repair-advanced-sign-in) |
| The maintenance credential was revoked, lost or rejected | [Recover with Keycloak stopped](#recover-with-keycloak-stopped) |
| Every administrator account was deleted | [Create a replacement administrator](#create-a-replacement-administrator) |
| Someone is locked out after failed sign-ins | Wait: the lockout is temporary. See [Realm policy defaults](../configure/administrator-sign-in.md#realm-policy-defaults). |

## Before any task: find the maintenance runtime

Every command on this page runs on the Linux host from the maintenance runtime
folder.

1. **Linux host:** run `grep '^root=' /opt/rokorag/start.sh`.
   - You should see: a line such as `root=/opt/rokorag/runtime-1a2b3c…`.
2. Go to that folder, for example `cd /opt/rokorag/runtime-1a2b3c…`.

**Checkpoint:** `ls .venv/bin/python` shows the file.

## Check identity maintenance

1. Run:

   ```bash
   sudo .venv/bin/python -m scripts.deploy identity-recovery \
     --config /var/lib/rokorag/installations/rokorag/settings.json --status
   ```

   - You should see: one line of JSON.

**Checkpoint:** read these fields:

| Field | Healthy value | Meaning |
| --- | --- | --- |
| `active_generation` | a name beginning `rokorag-host-maintenance-` | The credential in use. `null` means maintenance is unavailable. |
| `credential_age_days` | under about 90 | Setup and updates rotate it automatically once it is 90 days old. |
| `revoked` | `false` | `true` means it was revoked; see [Recover with Keycloak stopped](#recover-with-keycloak-stopped). |
| `retired` | `true` after the first administrator has signed in | The temporary setup account has been removed. |
| `cleanup_pending` | `false` | `true` means an earlier rotation has not finished: [rotate](#rotate-the-maintenance-credential) again, which finishes it first. Just after installation it can also mean the setup account is still being retired. |

## Rotate the maintenance credential

Rotate straight away if the Linux host's private files may have been read.
People can keep signing in throughout.

1. Run:

   ```bash
   sudo .venv/bin/python -m scripts.deploy identity-recovery \
     --config /var/lib/rokorag/installations/rokorag/settings.json --rotate
   ```

2. At **Confirm identity maintenance rotate? Type yes:**, type `yes`.
   - You should see: the command finish without an error.
   - If you see "No active maintenance credential; use offline recovery": follow
     [Recover with Keycloak stopped](#recover-with-keycloak-stopped).

**Checkpoint:** [Check identity maintenance](#check-identity-maintenance) shows a
new `active_generation`, `credential_age_days` of `0` and `cleanup_pending`
`false`.

If rotation is interrupted, run it again: it resumes, and the old credential is
only removed once the new one works.

## Revoke the maintenance credential

Revoking removes every maintenance credential. People can still sign in, but setup,
updates and identity repairs cannot change Keycloak until you recover.

1. Run:

   ```bash
   sudo .venv/bin/python -m scripts.deploy identity-recovery \
     --config /var/lib/rokorag/installations/rokorag/settings.json --revoke
   ```

2. At **Confirm identity maintenance revoke? Type yes:**, type `yes`.
   - You should see: "Identity maintenance revoked. Human sign-in remains
     available."
   - If you see "Credential revocation could not be confirmed": run it again. If
     it keeps failing, use
     [Recover with Keycloak stopped](#recover-with-keycloak-stopped).

**Checkpoint:** [Check identity maintenance](#check-identity-maintenance) shows
`revoked` `true`.

To restore maintenance later, follow
[Recover with Keycloak stopped](#recover-with-keycloak-stopped).

## Repair Advanced sign-in

Use this when the Console's **Advanced Identity Settings** button no longer signs
you in. Accounts, passwords, roles and enterprise sign-in settings are kept.

1. Run:

   ```bash
   sudo .venv/bin/python -m scripts.deploy identity-recovery \
     --config /var/lib/rokorag/installations/rokorag/settings.json
   ```

2. At **Repair Advanced identity sign-in? Type yes:**, type `yes`.
   - You should see: "Advanced identity sign-in repaired."
   - If you see "Identity repair failed; use offline host recovery": follow
     [Recover with Keycloak stopped](#recover-with-keycloak-stopped).

**Checkpoint:** in the Console, **Advanced Identity Settings** opens Keycloak's
administration console.

## Recover with Keycloak stopped

Use this when the maintenance credential was revoked, lost or rejected. It
creates temporary access, uses it to create a new maintenance credential and
repair Advanced sign-in, then removes the temporary access.

**Before you start, check:**

- **Nobody can sign in while this runs**, usually for a few minutes. Tell people
  first.
- You are on the Linux host that runs the Console. The database and Console must
  be running.
- This does not restore a lost database or reset anyone's password.

1. Run:

   ```bash
   sudo .venv/bin/python -m scripts.deploy identity-recovery \
     --config /var/lib/rokorag/installations/rokorag/settings.json --offline
   ```

2. At **Repair Advanced identity sign-in with temporary sign-in downtime? Type
   yes:**, type `yes`.
   - You should see: "Advanced identity sign-in repaired. Existing human
     passwords and roles were preserved."
   - If you see "Run recovery on the Docker node with the Console container":
     run it on that host.
   - If you see a message naming a temporary client beginning
     `rokorag-recovery-`: recovery failed part-way. Once sign-in works, delete
     that client from the `master` realm in Keycloak. Do not leave it there.

**Checkpoint:** [Check identity maintenance](#check-identity-maintenance) shows an
`active_generation` and `revoked` `false`, and people can sign in again.

## Create a replacement administrator

If every person's account has been deleted from a local (not enterprise)
installation, setup can create a new administrator. Disabled accounts count as
existing accounts: enable one in Keycloak instead if you can.

**Before you start, check:**

- The installation does not use Microsoft Entra, Okta or another identity
  provider. If it does, restore access through that provider: setup will not
  create a local account.
- You have the extracted release folder for the installed version.

1. **Linux host:** in the release folder, run `sudo ./setup.sh` and keep your
   saved choices.
   - You should see: "No users remain in the RokoRAG realm and federation is not
     configured. Create a replacement administrator."
2. Enter **Administrator username**, **Administrator email** and **Temporary
   administrator password** twice, as at installation.
3. Sign in as described in
   [Sign in for the first time](../install/install.md#stage-5-sign-in-for-the-first-time).

**Checkpoint:** the Console **Dashboard** opens. The new account has all three
administrator roles.

Installation settings and the Native pairing are kept. If setup is interrupted,
run it again: it continues with the same account.

## How identity maintenance works

### The maintenance credential

Setup creates a Keycloak client named `rokorag-host-maintenance-<id>` in the
`master` realm. It can only obtain tokens with its secret: it cannot sign in
interactively. It can manage the `master` and `rokorag` realms but cannot
impersonate users or create realms. It can still change identity settings, so
treat it as highly privileged.

The secret is kept only in
`/var/lib/rokorag/installations/rokorag/identity-maintenance/state.json`, readable
only by root. **Encrypt the Linux host's disk**: anyone with root, or with the
disk of an unencrypted host, can read it. It is never put in Console settings,
logs, diagnostics, release files, backups or long-running containers. Each
identity change runs in a short-lived container that receives the secret on
standard input. The Console has no administrator credential; Console actions that
would need one fail with "Identity maintenance requires the deployment host."

The credential does not expire by age, so an idle installation keeps working.
Setup and updates replace it once it is 90 days old. Rotation creates the new
client, checks that it works, switches to it, then deletes the old one. Each step
is saved, so interrupted rotations resume safely. Revocation deletes retiring and
pending clients first and the active one last, recording each deletion.

### Retiring the setup account

Keycloak starts with a temporary setup administrator. RokoRAG removes it once a
real administrator has proved they can sign in:

1. Setup records the setup account and the administrator you chose.
2. When that administrator signs in, after changing their temporary password and
   setting up an authenticator, the Console records that retirement can proceed.
3. A root-owned timer on the Linux host checks every 30 seconds, so retirement
   finishes even after setup has exited.
4. Before removing anything, it checks again that the administrator is enabled,
   has the Identity administrator role, and that maintenance access works.
5. The setup account is disabled, signed out and deleted. RokoRAG then confirms
   its password no longer works before turning off Keycloak's password grant for
   `admin-cli`.

Progress is saved, so interruptions are safe, and a deleted account is never
recreated. If the account cannot be identified exactly, retirement stops with a
message instead of guessing. When it is done, the timer is turned off and the
setup password is removed.

For how these checks are tested, see
[Identity maintenance testing](../develop/identity-maintenance-testing.md).
