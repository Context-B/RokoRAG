#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
set -eu

# The sentinel preserves trailing newlines removed by shell command substitution.
if ! secret_value=$(cat /run/secrets/POSTGRES_PASSWORD 2>/dev/null && printf '.'); then
    printf '%s\n' 'RabbitMQ startup: cannot read required secret POSTGRES_PASSWORD.' >&2
    exit 1
fi
RABBITMQ_DEFAULT_PASS=${secret_value%.}
export RABBITMQ_DEFAULT_PASS
unset secret_value

exec /usr/local/bin/docker-entrypoint.sh "$@"
