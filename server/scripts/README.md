# Developer scripts

Build, run, deploy, and test commands live here. Run them from the repository root
using the project's Python environment (or run the script in your IDE).

| Task | Command |
| --- | --- |
| Build/update the development deployment | `uv run python scripts/deploy.py update` |
| Rebuild images | `uv run python scripts/deploy.py update --rebuild` |
| Install/start the deployment | `uv run python scripts/deploy.py` |
| Preview deployment changes | `uv run python scripts/deploy.py plan` |
| Run the local API | `uv run python scripts/run.py` |
| Run automated tests | `uv run python scripts/test.py` |
| Apply pending database migrations | `uv run python scripts/deploy.py update` |

`deploy.py` is the single deployment command and owns install/update option parsing.
`installer.py` supplies Native prerequisite and pairing operations. Internal
workflow and Docker operation modules live together in `scripts/deployment/`:

```text
scripts/
  deploy.py
  installer.py
  deployment/
    install_workflow.py
    deploy_workflow.py
    docker_operations.py
    swarm_credentials.py
    requests.py
    workflow.py
```

Run `deploy.py --help` for commands or `deploy.py install --help` for installation
options. Internal modules are not standalone commands. Compose-only preparation
options (`--mode`, `--env-file`, `--example-file`, `--domain`) have been removed.
Fresh installations generate credentials directly into Swarm secrets; existing installations require their saved state.

`mcp_smoke_seed.py` seeds synthetic retrieval fixtures in a configured backend
environment. Deployment manages the shared Native gateway, and
`pycharm_debug.py` starts application modules with the container's IDE debugger.

Deployment configuration, templates, and Docker-specific pairing, GPU, readiness,
and Native gateway helpers remain in `deployment/`; application service modules remain with their services. Container
entry points such as the dbmate wrapper stay with their Docker build context.
The runner uses the active unittest suite in `tests/`. Older pytest-style files in
`test_app/` remain in place and are not included by this runner.

See [deployment instructions](../deployment/swarm/README.md) and the
[enterprise chat setup](../../docs/configure/chat-clients/native-chat-setup.md#enterprise-chat-identity) for environment setup.
