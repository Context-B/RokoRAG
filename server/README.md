# RokoRAG

RokoRAG is a self-hosted document indexing and retrieval system. It parses files,
builds a searchable index, and serves permission-aware search through its web
console, API, and chat integrations. A separate Windows Native Agent checks file
access against Windows permissions.

The application repository contains the API, console, indexing workers, deployment
configuration, and tests. The Windows Native application lives in this monorepo at `win-native/`.
See [Native registration](../docs/reference/native-protocol/enrollment.md) for the trust boundary.

Start with [install.md](../docs/install/install.md) for a development installation.
Use the [developer manual](../docs/develop/developer-manual.md) for build options and publishing,
removing, and auditing releases.
See [deployment/swarm/README.md](deployment/swarm/README.md) for Swarm deployment
settings and [docs/architecture.md](../docs/develop/architecture.md) for the system design.

Product text uses **RokoRAG**. Machine identifiers use `rokorag`, environment
keys use `ROKORAG_`, and .NET namespaces use `RokoRAG`.
