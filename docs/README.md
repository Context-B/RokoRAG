<!-- doc: id=readme; audience=RokoRAG users; applies_to=RokoRAG pre-release (documentation reorganisation in progress); reviewed=2026-11-24 -->

# RokoRAG documentation

RokoRAG is a self-hosted document search system. A Windows service, **Native**,
checks Windows file permissions; a **Docker application** on a separate Linux
host indexes documents and serves search to the **Console** and to chat clients
such as Claude and ChatGPT. See [Terms](reference/terms.md) for the names used
throughout.

The documentation is being reorganised. Pages not yet moved are linked from
their current location.

## Find a task

[How can I…](how-can-i.md) lists tasks by the question you would ask, with what
to check before you start and the steps to follow.

## Get help from a chat assistant

You can ask Claude, ChatGPT or another chat assistant to guide you through a
task. Attach the RokoRAG documentation bundle for your release to the
conversation and ask your question, for example "How can I use RokoRAG from
Claude Desktop?". The assistant asks what it needs to know, then takes you
through the task stage by stage.

Never give the assistant passwords, pairing codes, tunnel tokens or keys. No
RokoRAG task needs them in a chat.

## By role

| If you are… | Start with |
| --- | --- |
| Installing RokoRAG | [Install RokoRAG](../server/GettingStarted.md), [Platform setup](../server/docs/PLATFORM_SETUP.md), [HTTPS and certificates](../server/docs/HTTPS_SETUP.md) |
| Managing sign-in and roles | [Administrator sign-in](../server/docs/IDENTITY_SETUP.md) |
| Connecting chat clients | [How can I…: Connect chat clients](how-can-i.md#connect-chat-clients) |
| Managing models and indexing | [Model sources](../server/docs/MODEL_SOURCES.md), [Embedding models](../server/docs/EMBEDDING_MODELS.md), [Watched folders](../server/docs/NATIVE_STORAGE_CONSOLE.md) |
| Operating an installation | [Backups](../server/docs/BACKUP_EXPORTS.md), [Restore](../server/docs/RESTORE_BACKUP.md), [Native pairing](../server/docs/NATIVE_PAIRING.md), [Security audit](../server/docs/NATIVE_AUDIT.md) |
| Assessing security | [Deployment security](../server/docs/security.md), [Security architecture](../server/docs/SECURITY_ARCHITECTURE.md) |
| Writing documentation | [Writing RokoRAG documentation](develop/writing-documentation.md) |
