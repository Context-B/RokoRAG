<!-- doc: id=readme; audience=RokoRAG users; applies_to=RokoRAG pre-release (documentation reorganisation in progress); reviewed=2026-11-24 -->

# RokoRAG documentation

RokoRAG is a self-hosted document search system. A Windows service, **Native**,
checks Windows file permissions; a **Docker application** on a separate Linux
host indexes documents and serves search to the **Console** and to chat clients
such as Claude and ChatGPT. See [Terms](reference/terms.md) for the names used
throughout.

On a Windows WSL Containers installation, choose **Help** in the Console or Windows Setup/Control to open the operator guide for your installed release. Help can be read while offline.

The development branch also includes a single-workstation Windows deployment. See the [WSL Containers developer setup](../server/deployment/windows/README.md).

The documentation is being reorganised. Guides not yet rewritten in the task
format are listed under [Other tasks](how-can-i.md#other-tasks).

## Find a task

[How can I…](how-can-i.md) lists tasks by the question you would ask, with what
to check before you start and the steps to follow.

## Get help from a chat assistant

You can ask Claude, ChatGPT or another chat assistant to guide you through a
task. Attach the RokoRAG documentation bundle for your release to the
conversation and ask your question. The bundle is `docs/rokorag-docs.md` in the
extracted Linux release folder. For example, ask "How can I use RokoRAG from
Claude Desktop?". The assistant asks what it needs to know, then takes you
through the task stage by stage.

Never give the assistant passwords, pairing codes, tunnel tokens or keys. No
RokoRAG task needs them in a chat.

## By role

| If you are… | Start with |
| --- | --- |
| Installing RokoRAG | [Install RokoRAG](install/install.md), [HTTPS and certificates](install/https.md), [Start, stop and reset](operate/lifecycle.md) |
| Managing sign-in and roles | [Administrator sign-in](configure/administrator-sign-in.md), [Identity maintenance and sign-in recovery](operate/identity-maintenance.md) |
| Connecting chat clients | [How can I…: Connect chat clients](how-can-i.md#connect-chat-clients) |
| Managing models and indexing | [Model sources](configure/models/model-sources.md), [Embedding models](configure/models/embedding-models.md), [Watched folders](configure/watched-folders.md) |
| Operating an installation | [Backups](operate/backup-exports.md), [Restore](operate/restore-backup.md), [Native pairing](operate/native-pairing.md), [Security audit](operate/audit.md), [Update to a new release](operate/update.md) |
| Assessing security | [Deployment security](security/deployment-choices.md), [Security architecture](security/security-architecture.md) |
| Writing documentation | [Writing RokoRAG documentation](develop/writing-documentation.md) |
