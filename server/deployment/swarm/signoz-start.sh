#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
set -eu

# Read only the two known secret names; never evaluate secret contents as shell code.
if ! secret_value=$(cat /run/secrets/SIGNOZ_TOKENIZER_JWT_SECRET 2>/dev/null && printf '.'); then
    printf '%s\n' 'SigNoz startup: cannot read required secret SIGNOZ_TOKENIZER_JWT_SECRET.' >&2
    exit 1
fi
SIGNOZ_TOKENIZER_JWT_SECRET=${secret_value%.}
export SIGNOZ_TOKENIZER_JWT_SECRET
if ! secret_value=$(cat /run/secrets/SIGNOZ_USER_ROOT_PASSWORD 2>/dev/null && printf '.'); then
    printf '%s\n' 'SigNoz startup: cannot read required secret SIGNOZ_USER_ROOT_PASSWORD.' >&2
    exit 1
fi
SIGNOZ_USER_ROOT_PASSWORD=${secret_value%.}
export SIGNOZ_USER_ROOT_PASSWORD
unset secret_value

exec ./signoz-community "$@"
