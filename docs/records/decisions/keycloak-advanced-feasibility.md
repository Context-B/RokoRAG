# Advanced identity administration validation

Date: 2026-11-18. Decision: implement shared-login Advanced administration.
Revocation latency is accepted, not an implementation gate. No installed deployment
was modified by this validation.

## Reproducible probe

Run `tests/keycloak_advanced_lab.py` with the configured server Python and Docker.
It creates a disposable Keycloak 26.7.2 instance using the pinned deployment image,
generated credentials, a loopback port, and a temporary data volume. The volume
permits stop/start recovery testing. Container and volume are removed in `finally`.
Abrupt termination may require removing the container labelled
`rokorag.test=advanced-identity` and its `-data` volume.

The recorded run used Docker context `ragb-wsl`, reachable from Windows loopback.
The harness does not configure remote forwarding. This is HTTP form/redirect/cookie
simulation, not a rendered browser test. Its loopback cookie handling does not
validate production TLS. A master OIDC probe client uses the same browser-flow
binding as `security-admin-console` and calls the actual Admin REST API.
Native Chrome also reached the RokoRAG login page from the master console URL,
but UI automation could not submit the form; complete stock-console browser
navigation is not claimed.

## Production configuration exercised

The probe calls `configure_advanced_administration()` twice to verify reconciliation.
It exercises the production confidential client, exact callback, signature/issuer
validation, internal token/JWKS backchannel, create-only first-login flow,
subject-based master usernames, and FORCE role mapper. The browser flow selects
RokoRAG automatically without an identity-provider hint. Passwords are not copied.

| Check | Result |
| --- | --- |
| Initial application login | One credential form per user |
| Identity administrator enters master flow | No additional form; Admin REST 200 |
| Pipeline, Indexing, ordinary users | No additional form; Admin REST 403 |
| Linked master administrator credentials | Empty; no synchronized password |
| Source role removed, after 65 seconds | Old token rejected; refreshed token still authorizes |
| Master role after source removal | admin remains assigned |
| Explicit master role removal and logout | Refresh rejected; subsequent broker login denied administration |
| Offline recovery after disabling broker | Temporary bootstrap service repaired broker; temporary client deleted |
| Probe cleanup | Container and data volume removed |

Source-role removal alone does not promptly revoke master access. Reopening
Advanced can reuse its session. No custom revocation machinery was added.
See [Identity setup](../../configure/administrator-sign-in.md) for operational instructions. Identity
administrators are trusted to control the entire identity system, including
creation of independent grants.

## Remaining deployment validation

- Complete stock-console JavaScript navigation on the LAN HTTPS origin.
- MFA, enterprise OIDC, expired sessions, profile changes, and deliberate identity
  collisions. The create-only flow is configured; collision behavior is not tested.
- Audit actor correlation through Native event delivery.
- Live Swarm recovery orchestration. Unit tests cover command construction and
  cleanup, including failure. The isolated recovery probe uses Keycloak's file
  database, not deployed PostgreSQL/Swarm.

Targeted regression coverage includes navigation, bootstrap, administration,
host recovery, personal identity proxy, and connection identity routing. Master
and admin paths remain excluded from the MCP/tunnel proxy. The permanent
bootstrap credential is retired after a verified human sign-in and replaced by
a host-held maintenance credential; see [administrator sign-in](../../configure/administrator-sign-in.md).


## References

- [Keycloak 26.7.2 external role mapper](https://github.com/keycloak/keycloak/blob/26.7.2/services/src/main/java/org/keycloak/broker/oidc/mappers/ExternalKeycloakRoleToRoleMapper.java)
- [Keycloak 26.7.2 role update logic](https://github.com/keycloak/keycloak/blob/26.7.2/services/src/main/java/org/keycloak/broker/oidc/mappers/AbstractClaimToRoleMapper.java)
- [Host bootstrap and recovery](https://www.keycloak.org/server/bootstrap-admin-recovery)
