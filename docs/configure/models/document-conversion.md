<!-- doc: id=configure.models.document-conversion; audience=administrators; applies_to=RokoRAG pre-release; reviewed=2026-11-26 -->

# Document conversion and its models

RokoRAG converts documents with Docling. This page explains which models it uses,
where they are stored, and what optional features download.

## Docling runtime

Document conversion uses pinned upstream Docling Serve CPU or GPU images directly.
Setup selects the variant from the Docling device choice, independently of FastEmbed.
With a compatible NVIDIA GPU selected, Docling can accelerate document parsing.
Parsing speed can be up to 20 times faster for documents with images.

RokoRAG's admission wrapper, logging helper and model-path configuration are
versioned Swarm configs. Upstream baseline models remain in the image; picture
classification and chart extraction are disabled in RokoRAG requests. Old
picture-classification settings are ignored, and existing indexed text is not rewritten.

## Audio transcription

On Windows, select **Install audio transcription** on the storage page to install
the audio service and prepare Whisper tiny for the selected Docling device. New
installations leave this unchecked. To add audio later, reopen Setup for the
installed release, select **Install audio transcription** in **Change RokoRAG settings**, and save.
Updates keep the saved installation choice.
In the first-index wizard or **Pipeline config → Document parsing**, select **Transcribe audio files**
when you want to index speech. New installations start with transcription unchecked. When enabling it
for an existing watched folder, make sure its include patterns match your audio files. Turning it off
skips audio on subsequent indexing and preserves existing transcripts.

To install or remove the audio service on an existing Linux
installation, rerun `sudo ./setup.sh` from the release folder. At **Enable Docling
audio transcription?**, enter **y** to enable it or **n** to disable it. Press
**Enter** to keep the saved choice. New installations default to disabled.
For unattended upgrades with no saved audio choice, set
`settings.DOCLING_AUDIO_ENABLED` to `"true"` or `"false"` before running setup.
Enabling audio selects its matching CPU/GPU image and prepares Whisper tiny
(about 72 MiB). Disabling it omits the service and rejects audio inputs explicitly.
The audio image adds pinned Whisper dependencies and FFmpeg, but downloads no weights.

## Model storage

Models live under `/var/lib/rokorag/models/<model-id>/<revision>`, outside release
directories and application data volumes. Upgrades and normal reset operations
do not delete this cache. `shared/docling-models.json` records reviewed sources,
revisions, licenses, exact file sizes and SHA-256 hashes. Setup prepares the 8.6 MiB
Latin OCR supplement once. English and Chinese OCR use upstream's baseline files.

Code and formula understanding share one approximately 611 MiB CodeFormulaV2
download. Enabling either in Pipeline Config saves a durable request; the model
worker prepares it in the background. The Console shows download/verification
status and failures, with automatic retry every 30 seconds. Processing that requests
these features waits for readiness instead of silently dropping them. These
features require a GPU. Turning a feature off retains its verified download.

Downloads use per-model locks, resumable staging files, checksum verification and
atomic directory publication. A model is not usable before its readiness marker is
published. An incomplete published revision is retained with an `.invalid-...`
suffix only after a verified replacement is available; no other revisions are removed.
Runtime model views retain upstream files and link external revisions;
conversion does not fetch optional weights. The model worker has no Docker socket
or Native enrollment credential. Its only host write mount is the model cache.

## Installing without internet access

Copy a verified model cache from a connected Linux host in addition to a release
built with all images; the image archive does not contain these external model
files. Preserve the revision directories and readable permissions.

A complete bundled image archive contains every variant. If an import is needed,
Docker loads the whole archive, including unselected GPU and audio images, and
setup says so. Registry installations fetch only the selected images.

## Disk planning

Before getting images, setup prints and saves `resources.plan.json` beside the
installation state. It lists the selected images, their services, cache actions,
known sizes and required model downloads. Replicas share image resources. Disabled
audio, MCP and observability services are excluded. Unknown image sizes are
labelled, so the known storage subtotal is not a complete disk-space minimum.
Shared layers can reduce it, while download and extraction staging adds space.
