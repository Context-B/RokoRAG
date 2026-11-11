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

Subsequent runs preserve configured accounts, passwords, MFA and federation settings
without asking for account details again. An interrupted setup can be rerun; a
previously created administrator's password is not reset. Use that account's existing
password even if you entered another password while retrying account creation.

Setup will not elevate an unrelated existing Keycloak user just because its username
matches the requested administrator. Choose a new username in that case. A failed
organizational configuration requires repair in Keycloak instead of automatic
replacement with a standalone account.

Existing no-auth installations must create an administrator during their next setup.
Indexed data, installation settings and Native pairing are retained. If initial
account creation is required, run setup interactively without `--yes`. Unattended
updates of already configured installations do not prompt.

Recover an existing account through Keycloak's normal administrative recovery
process. Rerunning installation does not reset credentials.

The database migration removes the retired setup-key and browser-claim state from
installations that previously used it. Older setup-key instructions no longer apply.

Console sessions expire after 30 minutes without requests or 12 hours in total.
Signing in again starts a new session. Every search must still pass Native's file
permission checks; `MCP_DOCUMENT_AUTHZ_STUB=true` is not supported.

## Connector migration status

Personal connector and citation browser sign-in are implemented. See
[Personal sign-in](PERSONAL_CHAT_AUTHORIZATION.md) for current behavior and
remaining acceptance checks.
