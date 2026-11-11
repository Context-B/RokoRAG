# Native gateway network-isolation experiment

This standalone lab tests whether one Envoy gateway can identify callers by
role-specific overlay networks and listeners bound to their respective local IPs.
It does **not** change the RokoRAG stack, Native pairing, firewall, Docker daemon
configuration, or application data. It publishes no ports and mounts no secrets
or Docker socket. The mock Native gRPC backend runs on gateway loopback only.

## Run on a Linux Swarm manager

Copy this directory to the machine. Requires Bash, Docker Engine in Swarm manager
mode, and Docker build support for building this small test image. Building fetches
the Go builder, pinned Envoy image, and Go modules; it does not build RokoRAG images.

```bash
cd gateway-isolation-lab
sudo bash lab.sh build
sudo bash lab.sh up
sudo bash lab.sh replace
```

`up` creates three labelled, encrypted, non-attachable overlay networks, one
gateway service, and three short-lived client services. Clients attach only to
their own network. No service joins the application networks. Default placement
is on the manager, including on a multi-node cluster. All gateway address discovery
happens inside the gateway; its container has no access to the Docker API.

Default subnets are `10.231.201.0/24`, `10.231.202.0/24`, `10.231.203.0/24`.
Choose unused ranges before `up` if these conflict with your network:

```bash
sudo env CONSOLE_SUBNET=10.240.201.0/24 INDEXER_SUBNET=10.240.202.0/24 \
  OUTSIDER_SUBNET=10.240.203.0/24 bash lab.sh up
```

The gateway binds Console port 18081 only to its Console-network IP and indexer
port 18082 only to its indexer-network IP. It refuses startup if either subnet
matches zero or multiple local addresses. Startup health checks require both
listeners to respond. Restarting the task rediscovers addresses automatically.

## Assertions

Each client tests both ports on **both gateway task IPs**, not just service DNS:

| Caller | Own role, own network IP | Other port, own network IP | Either port, other network IP |
|---|---|---|---|
| Console | HTTP and real unary gRPC must return `console` | Must reject TCP connection | Must reject TCP connection |
| Indexer | HTTP and real unary gRPC must return `indexer` | Must reject TCP connection | Must reject TCP connection |
| Unrelated client | No access to either role | No access | No access |

Allowed requests include forged duplicate `x-lab-role` headers/metadata. The
gRPC backend returns the role actually received from Envoy, and the client checks
it exactly. A forbidden listener accepting TCP is a failure even if HTTP or gRPC
would later reject the call. Allowed-path failures also fail the test, so a dead
gateway cannot produce a passing isolation result. Task replacement during a test
invalidates the result. Logs and nonzero exit status identify failure.

## Negative control (must fail)

```bash
sudo bash lab.sh wildcard
```

This deliberately changes both listeners to `0.0.0.0`. Expect nonzero exit and
`FAIL ... reached forbidden listener` for both role clients. It demonstrates that
separate overlay networks **alone** do not isolate wildcard-bound role ports.
Restore correct binding afterwards:

```bash
sudo bash lab.sh bound
```

## Repeatability and multi-node checks

`replace` forces a gateway task replacement and reruns the entire matrix with the
current task addresses. Swarm may reuse the IP; the output records actual addresses.
Use `check` to rerun without changing the gateway. Use `status` to see tasks/logs.

For cross-node testing, use the same built image on both nodes (load it on each,
or push to a reachable registry). Set `LAB_IMAGE`, `GATEWAY_NODE`, and `CLIENT_NODE`
to the image reference and Docker node **IDs**. Pass the same values on subsequent
commands, including `replace`, `wildcard`, and `bound`. Run `down` before changing
gateway placement. For example:

```bash
sudo docker node ls
sudo env LAB_IMAGE=registry.example/lab:tested \
  GATEWAY_NODE=<gateway-node-id> CLIENT_NODE=<different-node-id> bash lab.sh up
```

The script deliberately does not restart Docker or move existing application
services. On a disposable test host, restart Docker yourself, then run `check`.
If gateway and client nodes differ, test each node restart separately.

## Cleanup

```bash
sudo bash lab.sh down
```

Only the exact lab service/network names with the lab ownership label are removed.
The test image/build cache is retained for reruns. Partial `up` failures can also
be cleaned with `down`. There are no application volumes to delete.

## Scope

This tests a candidate network boundary, not a complete production gateway.
It does not test Native TLS, user authorization, pairing replacement, certificate
reloads, replicas, IPv6, or a compromised Docker host. The test clients represent
ordinary unprivileged application processes; raw-packet attacks and privileged
containers are outside this harness. The production operation allowlist and
signed user-assertion verification remain separate requirements.

Do not treat a single-node pass as proof of multi-node behavior. Cross-node
placement and daemon restart checks must also pass before adopting this design.
