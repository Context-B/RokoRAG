# Release compliance evidence

This is an outstanding release-evidence checklist, not a completed licensing audit.
The previous source-only delivery assumptions no longer describe release artifacts.
RokoRAG-authored source declares GPL-3.0-only; third-party components retain their
own terms. Review actual artifacts and applicable terms before publication.

## Distribution inventory

| Artifact | Contents to inventory | Evidence source |
| --- | --- | --- |
| Published RokoRAG images | Python wheels, native libraries, application code and browser assets | `build/scripts/build_release.py`, Dockerfiles and `uv.lock`; inspect final image contents |
| Bifrost adapter image | Copied upstream Bifrost binary, adapter and bundled dependencies | `deployment/Dockerfile.bifrost`, `deployment/bifrost/LICENSE` and `deployment/bifrost/THIRD_PARTY_NOTICES.md` |
| GPU FastEmbed image | ONNX Runtime GPU and CUDA/cuDNN user-space libraries | `deployment/Dockerfile.fastembed`, locked NVIDIA packages and final filesystem |
| Linux Docker TAR | Deployment runtime and optional upstream/RokoRAG image archives | Release manifest and image digests; `--bundle-images`/`--bundle-own-images` selection |
| Windows Native ZIP | Self-contained .NET runtime, Native assemblies and NuGet dependencies | Native publish output, `Directory.Packages.props` and release manifest |
| Console desktop bundles | Go proxy binaries and their module dependencies, including SSPI | `clients/claude-desktop/go.mod`, binary build metadata and bundle manifests |
| Downloaded models | FastEmbed and Docling model artifacts, separately from software licenses | Exact model revisions, downloaded files and publisher terms |

The compatibility service name `litellm` does not indicate a shipped LiteLLM binary
or an enabled LiteLLM Admin UI. Bifrost routing is the current model gateway.
Published images distribute their installed dependencies even when upstream images
are pulled separately. Optional image archives add further distributed artifacts.

## Required release evidence

- [ ] Generate a versioned artifact inventory and SBOM for each image and platform bundle.
- [ ] Record source commit, component versions, artifact digests and distribution method.
- [ ] Supply required license texts and notices for the actual delivered files.
- [ ] Review Python/native dependencies, including psycopg and certifi, against their applicable terms.
- [ ] Review every distributed CUDA/cuDNN file; publishing GPU images makes this a current release gate, not a hypothetical offline-only concern.
- [ ] Include the Native NuGet and Go proxy dependency inventories.
- [ ] Complete project NOTICE and consistent license coverage for the repository and client artifacts.
- [ ] Review remaining CDN browser assets and their delivery/notice requirements.
- [ ] Review model licenses and commercial-use eligibility for the exact downloaded revisions.
- [ ] Record the release owner's disposition of unresolved or conflicting license metadata.
- [ ] Verify corresponding-source/source-offer requirements where applicable.

The previously linked dependency license audit and JSON inventory are absent from
the repository. Regenerate them from actual release contents before treating that
evidence as complete. Existing Bifrost notices are useful evidence but do not certify
all RokoRAG release artifacts. This change does not publish artifacts or assert that
redistribution obligations have been satisfied.
