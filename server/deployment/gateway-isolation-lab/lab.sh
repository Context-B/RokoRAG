#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

# Fixed, separately labelled names. Never touch the RokoRAG application stack.
prefix=rokorag-isolation-lab
label=rokorag.isolation-lab
image=${LAB_IMAGE:-rokorag-isolation-lab:local}
console_subnet=${CONSOLE_SUBNET:-10.231.201.0/24}
indexer_subnet=${INDEXER_SUBNET:-10.231.202.0/24}
outsider_subnet=${OUTSIDER_SUBNET:-10.231.203.0/24}
gateway=$prefix-gateway

owned() {
    local kind=$1 name=$2
    test "$(docker "$kind" inspect --format '{{index .Spec.Labels "rokorag.isolation-lab"}}' "$name" 2>/dev/null || true)" = true && return 0
    if [ "$kind" = network ]; then
        test "$(docker network inspect --format '{{index .Labels "rokorag.isolation-lab"}}' "$name" 2>/dev/null || true)" = true && return 0
    fi
    echo "Refusing to modify unverified $kind $name" >&2; return 1
}
running_task() {
    local name=$1 task
    for task in $(docker service ps -q --filter desired-state=running "$name"); do
        if [ "$(docker inspect --format '{{.Status.State}}' "$task")" = running ]; then
            echo "$task"; return 0
        fi
    done
    return 1
}
wait_gateway() {
    local deadline=$((SECONDS+90))
    while (( SECONDS < deadline )); do
        if running_task "$gateway" >/dev/null; then return 0; fi
        sleep 2
    done
    docker service ps --no-trunc "$gateway"
    docker service logs --tail 30 "$gateway"
    echo 'Gateway did not become ready in 90s.' >&2; return 1
}
network_address() {
    local task=$1 network=$2 id
    id=$(docker network inspect --format '{{.Id}}' "$prefix-$network")
    docker inspect --format "{{range .NetworksAttachments}}{{if eq .Network.ID \"$id\"}}{{range .Addresses}}{{println .}}{{end}}{{end}}{{end}}" "$task" | sed 's|/.*||' | sed '/^$/d'
}
check() {
    owned service "$gateway"
    wait_gateway
    local task console_ip indexer_ip role name job state code deadline failed=0
    task=$(running_task "$gateway")
    console_ip=$(network_address "$task" console)
    indexer_ip=$(network_address "$task" indexer)
    test -n "$console_ip" && test -n "$indexer_ip"
    echo "Testing task $task: console=$console_ip indexer=$indexer_ip"
    for role in console indexer outsider; do
        name=$prefix-check-$role
        if docker service inspect "$name" >/dev/null 2>&1; then
            owned service "$name"; docker service rm "$name" >/dev/null
        fi
        docker service create --quiet --detach=true --no-resolve-image --name "$name" \
            --label "$label=true" --network "$prefix-$role" \
            --constraint "node.id==$client_node" --restart-condition none \
            --entrypoint /lab/helper "$image" check "$role" "$console_ip" "$indexer_ip" >/dev/null
        deadline=$((SECONDS+90)); state=''
        while (( SECONDS < deadline )); do
            job=$(docker service ps -q "$name" | head -n 1)
            if [ -n "$job" ]; then
                state=$(docker inspect --format '{{.Status.State}}' "$job")
                case "$state" in complete|failed|rejected) break;; esac
            fi
            sleep 2
        done
        docker service logs --raw "$name" 2>&1
        code=$(docker inspect --format '{{.Status.ContainerStatus.ExitCode}}' "${job:-missing}" 2>/dev/null || echo unknown)
        if [ "$state" != complete ] || [ "$code" != 0 ]; then
            docker service ps --no-trunc "$name"; failed=1
        fi
    done
    # A task replacement during the matrix invalidates the results.
    if [ "$(running_task "$gateway" || true)" != "$task" ]; then
        echo 'Gateway changed during testing; result is invalid. Rerun check.' >&2; return 1
    fi
    if [ "$failed" = 1 ]; then echo 'FAIL: isolation or allowed connectivity failed.'; return 1; fi
    echo 'PASS: HTTP, gRPC, forged roles, cross-port, cross-network IP, and outsider checks.'
}

command=${1:-help}
if [ "$command" = help ]; then
    echo 'Usage: sudo bash lab.sh build|up|check|replace|wildcard|bound|status|down'
    exit 0
fi
if [ "$command" = build ]; then docker build -t "$image" .; exit; fi
if [ "$(docker info --format '{{.Swarm.ControlAvailable}}')" != true ]; then
    echo 'Run on an existing Swarm manager. This experiment will not initialize or reset Swarm.' >&2; exit 1
fi
manager=$(docker info --format '{{.Swarm.NodeID}}')
gateway_node=${GATEWAY_NODE:-$manager}
client_node=${CLIENT_NODE:-$manager}
case "$command" in
up)
    docker image inspect "$image" >/dev/null || { echo 'Build first: sudo bash lab.sh build'; exit 1; }
    for name in "$gateway" "$prefix-console" "$prefix-indexer" "$prefix-outsider"; do
        if docker service inspect "$name" >/dev/null 2>&1 || docker network inspect "$name" >/dev/null 2>&1; then
            echo "Already exists: $name. Use check or down; up will not overwrite it."; exit 1
        fi
    done
    for role in console indexer outsider; do
        variable=${role}_subnet
        docker network create --driver overlay --opt encrypted --label "$label=true" \
            --subnet "${!variable}" "$prefix-$role" >/dev/null
    done
    docker service create --quiet --detach=true --no-resolve-image --name "$gateway" \
        --label "$label=true" --network "$prefix-console" --network "$prefix-indexer" \
        --constraint "node.id==$gateway_node" --replicas 1 --restart-max-attempts 3 \
        --health-cmd "/lab/helper ready $console_subnet $indexer_subnet" \
        --health-interval 2s --health-timeout 3s --health-retries 3 --health-start-period 5s \
        --entrypoint /lab/helper "$image" gateway "$console_subnet" "$indexer_subnet" bound >/dev/null
    check
    ;;
check) check;;
replace|wildcard|bound)
    owned service "$gateway"
    mode=bound; [ "$command" != wildcard ] || mode=wildcard
    # Read the network subnets, not the caller's current environment defaults.
    console_subnet=$(docker network inspect --format '{{(index .IPAM.Config 0).Subnet}}' "$prefix-console")
    indexer_subnet=$(docker network inspect --format '{{(index .IPAM.Config 0).Subnet}}' "$prefix-indexer")
    docker service update --detach=false --force --args "gateway $console_subnet $indexer_subnet $mode" "$gateway" >/dev/null
    check
    ;;
status)
    docker service ls --filter "label=$label=true"
    docker service ps --no-trunc "$gateway"
    docker service logs --tail 30 "$gateway"
    ;;
down)
    for name in "$prefix-check-console" "$prefix-check-indexer" "$prefix-check-outsider" "$gateway"; do
        if docker service inspect "$name" >/dev/null 2>&1; then owned service "$name"; docker service rm "$name"; fi
    done
    for role in console indexer outsider; do
        name=$prefix-$role
        if docker network inspect "$name" >/dev/null 2>&1; then
            owned network "$name"
            removed=false
            for attempt in {1..30}; do
                if docker network rm "$name" 2>/dev/null; then removed=true; break; fi
                sleep 2
            done
            $removed || { echo "Could not remove $name; retry down after tasks exit."; exit 1; }
        fi
    done
    ;;
*) echo "Unknown command: $command" >&2; exit 1;;
esac
