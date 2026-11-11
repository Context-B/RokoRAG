# RokoRAG SigNoz Topology

Use the digest-pinned `signoz/signoz-community` image in both Swarm and Compose.
The `signoz/signoz` image includes enterprise packages and is not an acceptable
substitute. The release secret adapter preserves the community image's
`signoz-community` entrypoint; it does not rebuild or replace the SigNoz binary.
Review generated Foundry output for this distinction before accepting upgrades.

This separate Compose project contains SigNoz, its OpenTelemetry Collector,
ClickHouse telemetry storage, a single-node ClickHouse Keeper, and the required
schema bootstrap jobs. Keeper is the Foundry-default coordination backend and
avoids the JVM footprint of ZooKeeper while retaining its compatible protocol.
The baseline was generated from `casting.yaml` with SigNoz Foundry and then
adapted for RokoRAG Docker log ingestion and local port conventions.

Runtime instructions, port overrides, retention warnings, and the observability
boundary are documented in [Deployment Project](../README.md#operational-logs-with-signoz).
The repository-owned collector configuration also normalizes Docker metadata,
removes ANSI colour codes, and maps supported JSON/text formats to the native
OpenTelemetry timestamp and severity fields. Extend it with a live parser probe
whenever a service changes its log format.
Keep `casting.yaml` as the reproducible Foundry input. Regeneration is an explicit
upgrade operation: review the generated diff, preserve the RokoRAG collector
metadata transforms and Fluent Forward receiver, pin tested image digests, and
rerun the documented health and ingestion checks before accepting it.
