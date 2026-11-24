# Recorded local experiment

Environment: Docker Engine 29.8.2, Linux containers in Ubuntu-24.04 on WSL,
one existing Swarm manager. Envoy image pinned in the Dockerfile. Helper compiled
with Go 1.26.2 for linux/amd64 and built using Dockerfile.local.

| Experiment | Result |
|---|---|
| Network-specific binding, initial task | PASS: allowed HTTP and gRPC; forged role metadata overwritten; all forbidden TCP paths blocked |
| Forced gateway replacement | PASS: addresses changed from `.3` to `.7` on both role subnets; same matrix passed without editing addresses |
| Wildcard binding negative control | Expected FAIL: Console reached indexer port on Console IP; indexer reached Console port on indexer IP |
| Restore network-specific bindings | PASS: full matrix passed again at new `.13` addresses |

The results support further testing of network-specific listeners. They do not
establish a production security guarantee. Multi-node placement, Docker daemon
restart, and the actual Linux VM remain untested. No Native credentials were used
and no application services were modified.
