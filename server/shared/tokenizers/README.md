# Cloud embedding tokenizers

`cohere-embed-english-light-v3.json` is the unmodified tokenizer published by
CohereLabs for `embed-english-light-v3.0`:

- Repository: https://huggingface.co/CohereLabs/Cohere-embed-english-light-v3.0
- Revision: `af99964c9f9b5356e7c690bec577743df457fcb2`
- File: `tokenizer.json`
- SHA-256: `243655762254d2a961c98b2b8b9d5783dfdb66ff0be4dee94207fb94b35938a0`

The asset is packaged with `shared` so Console and workers use the same tokenizer
without downloading anything at runtime. It contains tokenizer data, not model weights.
Runtime preparation disables padding/truncation and limits content to 508 tokens,
matching the live Cohere API rejection of a 509-token text (2026-10-25). This is
the usable text budget within the advertised 512-token model context; we count
content without adding model special tokens. Query/document tasks are passed as API
parameters; no textual prefixes are added. The gateway requests `truncate=NONE`
so the provider rejects any remaining over-limit input rather than discarding text.

Preparation revision `content-limit-508-v2` replaces the earlier one-token-too-large
budget. A pending rebuild using the old snapshot must be cancelled and reapplied
after deployment. The current searchable index is retained until the new rebuild
finishes; files do not need parsing again.
