# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Route-independent identity for a configured embedding model and dimensions."""
import hashlib
import json


def embedding_space(profile):
    identity = [str(profile['model_reference']), profile['vector_dimensions']]
    if profile.get('document_format'):
        identity.append(profile['document_format'])
    if profile.get('provider_model'):
        identity.append({'provider_model': profile['provider_model']})
    return hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
