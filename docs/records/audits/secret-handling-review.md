<!-- doc: id=records.secret-handling-review; audience=developer; status=historical; reviewed=2026-11-26 -->
# Secret handling review (2026-11-13)

> **Historical record.** This review describes the stack on 2026-11-13. Follow-up 1
> has since been implemented as the host maintenance credential; see
> [Identity maintenance](../../operate/identity-maintenance.md). Do not use this
> page as a description of current behaviour.

The stack uses Swarm secrets. The launcher reads their mounted files and
exports values only to its child process, rather than embedding values in service
specifications. PostgreSQL and oauth2-proxy already consume secret files directly.
The audit worker receives the shared database credential, not the Keycloak
administrator password; Console uses both for setup verification.

| Credential | Consumers at the time |
| --- | --- |
| PostgreSQL password | PostgreSQL, Keycloak, Console, application, indexing/scan/model/configuration/audit workers, tunnel manager, BiFrost and migrations |
| Same password used for RabbitMQ | RabbitMQ, application, indexing and scan workers |
| Keycloak bootstrap administrator password | Keycloak and Console |
| OIDC client/cookie secrets | Console, oauth2-proxy and signoz-authz according to their roles |
| BiFrost master key | Console, application, indexing/scan workers and BiFrost |
| SigNoz tokenizer/root credentials | SigNoz |

Recommended follow-up:

1. Replace ongoing bootstrap administrator password grants with a dedicated
   confidential service account. Determine the minimum roles needed for existing
   identity setup/reconciliation and audit policy/probe operations across both
   realms before removing bootstrap access; retain an explicit recovery path.
   *(Implemented.)*
2. Give RabbitMQ its own password, Keycloak its own database role, and the audit
   worker a role restricted to reading source history and maintaining its delivery
   receipts/status. Separate migration privileges from runtime privileges. Rotate
   credentials through a coordinated update so existing volumes remain usable.
3. Read mounted files directly in application code where supported and avoid
   inherited credential environment variables. Restrict mounts to consumers and
   their service users. This reduces accidental exposure; it cannot protect a
   secret from a compromised process that is authorized to consume it.

[Docker documents](https://docs.docker.com/engine/swarm/secrets/) encrypted Swarm
storage/transport and in-memory mounts for Linux containers. Docker administrators
can still execute commands in recipient containers and read those files. Host
root and Docker administration remain trusted. Swarm autolock protects manager
keys across restarts but introduces a manual unlock/recovery requirement
([Docker autolock documentation](https://docs.docker.com/engine/swarm/swarm_manager_locking/));
it does not prevent access by an administrator of an unlocked running system.
Changing the secret store alone would not remove these trust boundaries.
