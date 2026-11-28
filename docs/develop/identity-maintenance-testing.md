<!-- doc: id=develop.identity-maintenance-testing; audience=developer; reviewed=2026-11-26 -->
# Identity maintenance testing

Ordinary regressions run with the normal suite. The identity workflow described in
[Identity maintenance and sign-in recovery](../operate/identity-maintenance.md)
has two additional opt-in checks. Both create and destroy their own resources and
never touch a running stack.

Isolated Keycloak: permission scope, brokered sign-in without duplicate MFA,
revocation behaviour and the offline recovery path:

```text
python -m tests.keycloak_advanced_lab
```

Disposable single-node Swarm: the real host maintenance jobs against a real
Keycloak service and PostgreSQL, including bootstrap retirement. Set
`ROKORAG_ACCEPTANCE_CONSOLE_IMAGE` to an image containing console/services and
`ROKORAG_ACCEPTANCE_KEYCLOAK_IMAGE` to the repository Keycloak image, then run:

```text
python -m tests.swarm_identity_acceptance
```

Both images are the ones the deployment build produces (`scripts/deploy.py
update` builds locally built images; `--rebuild` forces it). The console image
needs the npm CSS stage, so use the tag that build produced rather than building
`deployment/Dockerfile.console` by hand on a host without npm.

The Swarm check requires an active single-node Swarm and locally built images,
and prints one JSON line per check with no credential, token or password. The
Keycloak image must be the repository's, because only that image expands the
`@@SECRET:@@` environment mapping; the upstream image rejects a bootstrap
username without a literal password.
