<!-- doc: id=readme; audience=RokoRAG users; applies_to=RokoRAG pre-release (documentation reorganisation in progress); reviewed=2026-11-24 -->

# RokoRAG documentation

## Engineering Preview — Evaluation Only

RokoRAG indexes your documents and lets you search them directly from the web and desktop versions of Claude and ChatGPT. Search results respect each user’s Windows file permissions. I’m sharing this preview so you can evaluate these capabilities and review the architecture.

The current implementation uses more memory and takes longer to deploy than I intended. I’m planning a revised implementation to address both issues and recommend waiting for that release before adopting RokoRAG in production.

## Downloads

Open [GitHub Releases](https://github.com/Context-B/RokoRAG/releases), expand **Assets** for the release you want, and choose **one** deployment below. Download the matching `.sha256` file for each installer or archive to verify it. You can skip the source code and `release-artifacts.json`.

### WSLC + Win

**One Windows x64 PC.** Download **`RokoRAG-Setup-<version>.exe`**. Setup installs both the Windows Native Agent and the application using WSL Containers (WSLC). Skip the ZIP and TAR files.

See the [Windows installation guide](wslc/guide.md). Offline help is available from Windows Setup, Control and the Console.

### Docker/Linux + Win

**Two machines.** Download **both archives from the same release**. Skip the Windows Setup EXE.

1. **Windows x64** — `rokorag-native-<tag>-win-x64.zip` installs the Native Agent, which checks Windows file permissions.
2. **Linux x86-64** — `rokorag-docker-<tag>-linux-amd64.tar` installs the Docker application, which indexes documents and serves search requests.

Follow the [installation and pairing guide](install/install.md), starting on Windows.

## Documentation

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
