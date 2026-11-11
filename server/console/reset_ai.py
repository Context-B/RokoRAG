# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Explicit development reset of model configuration; never invoked by deployment."""
import argparse
from console.services.litellm_model_service import LiteLlmModelService
from shared.model_sources import ModelSourceStore


def reset(service, store):
    # Bifrost has no persistent deployment registry; the next request reads this one.
    store.query("DELETE FROM ai.embedding_profiles WHERE route_type='cloud_litellm'", fetch=False)
    store.query('DELETE FROM ai.model_deployments', fetch=False)
    store.query('DELETE FROM ai.model_sources', fetch=False)


def main():
    parser = argparse.ArgumentParser(description='Remove RokoRAG model deployments, sources, and cloud embedding selections. Native keys, FastEmbed and indexed files are untouched.')
    parser.add_argument('--reset-development-ai', action='store_true', required=True)
    parser.parse_args()
    reset(LiteLlmModelService.from_environment(), ModelSourceStore())
    print('AI configuration reset. Configure sources and models, then select an embedding model.')


if __name__ == '__main__':
    main()
