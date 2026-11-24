# Error preservation audit

## Task

Audit exception boundaries across the codebase for handlers that catch a useful
failure and replace it with a generic message. The audit should cover HTTP and
gRPC clients, model providers, storage and parsing adapters, worker boundaries,
deployment commands, and Console actions.

Start with searches for broad `except Exception` handlers, `raise ... from`
wrappers, generic `HTTPException` responses, and messages such as `failed`,
`unable`, or `error` that omit the caught exception. Review each result rather
than changing matches mechanically; public responses may require redaction even
when internal logs retain the full cause.

For each exception boundary:

- preserve the original exception with `raise ... from error`;
- include the exception type and safe diagnostic detail in structured internal
  logs, with correlation identifiers where available;
- return or persist an actionable, sanitized error instead of a generic label;
- distinguish invalid input and configuration from transient dependency or
  runtime failures so retry behavior remains correct;
- add a regression test showing that the original cause remains observable and
  that its retry classification is preserved.

Record intentional redactions and generic public messages with a comment that
identifies where the complete safe diagnostic is logged. The task is complete
when every reviewed wrapper is either corrected or documented as intentionally
sanitized, and CI includes focused tests for the corrected boundaries.

## Audit result

The initial audit was completed on 2026-09-24. Corrected boundaries cover
FastEmbed model download and inference, BiFrost deployment, Native storage,
search API failures, sync-run credential validation, MCP search transport,
MCP token verification, OAuth metadata forwarding, and tunnel lifecycle
management.

Public authentication, authorization, pairing, and remote-response messages
remain deliberately sanitized. Their internal paths now preserve a chained
exception or emit a safe diagnostic containing the failure type, origin, and
available status code without rendering credentials, query text, remote bodies,
or exception messages that may contain provider data.
