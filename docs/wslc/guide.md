# Windows operator guide

## Getting started {#index}

1. [Install RokoRAG](#install) on the Windows PC that will host the application.
2. [Sign in](#sign-in) to the Console and [test the indexing pipeline](#pipeline).
3. [Index a folder](#folders), then [find your first document](#search).

If you cannot sign in, open **Start → RokoRAG → RokoRAG → Help** and choose [Recover administrator sign-in](#recover). For installation or processing failures, [find diagnostic logs](#logs).

## Install RokoRAG {#install}

Run the signed RokoRAG Setup executable on the Windows host. On **Check this PC**, resolve any prerequisites shown. If WSL requires a restart, save your work and choose **Restart now**. Windows may ask for administrator approval.

If you close Setup before restarting, reopening it returns you to **Restart Windows to continue**. Signing out and back in also leaves the restart pending. Choose **Restart now** or use **Start → Power → Restart** manually. Sign back in with the same Windows account and reopen Setup if it does not start automatically.

Choose storage on a local disk with enough free space for the application, model files and index.

Review the Windows identity used for document access, the Console address and the resources allocated to WSL. Record the administrator username and keep the temporary password privately. At the review screen confirm the settings and choose **Install**. The first installation pulls container images and checks services. When **RokoRAG is ready** appears, choose **Open Console**.

On the storage page, **Embedding memory budget (MiB)** is a planning allowance shared across all local embedding replicas. New installs default to 2,048 MiB. Use zero for hosted-only planning. We recommend 2,048 MiB or more for local embedding in production. Evaluation workloads can use less. Larger models and concurrent requests may need more memory. Setup and the Console show a warning below 2,048 MiB and allow either provider. **PostgreSQL memory budget (MiB)** sets the database limit. We recommend 2,048 MiB or more for PostgreSQL in production. Evaluation workloads can use less. Setup shows the estimated remainder and accepts a smaller budget or one above the estimate within the WSL allocation. Choose **Use recommended budget** to resume automatic sizing.

Under **Docling device**, choose a compatible NVIDIA GPU to accelerate document parsing. Parsing speed can be up to 20 times faster for documents with images.

To change the budget later, open **RokoRAG Setup → Change settings** and save the new value. Saving restarts the deployment. During upgrade review, **Back** opens the resource choices.

## Sign in and manage access {#sign-in}

Open the Console address shown by Setup or Control. At first sign-in enter the administrator username and temporary install password, choose a permanent password and complete the authenticator enrollment shown by the sign-in service. The Dashboard shows the installed release.

An identity administrator can open **Identity management** from the Dashboard to manage users and group memberships. Pipeline administration controls model and extraction settings. Indexing administration controls locations, folders and indexing. For a lost password or authenticator, use [Windows account recovery](#recover).

## Test the indexing pipeline {#pipeline}

From the Dashboard choose **Continue setup**. Choose local processing to keep document embeddings on this machine, or select a configured cloud provider. Select a model, wait for any download, and choose your document extraction options.

Select **Confirm and test pipeline**. Setup reads a small document and sends the extracted text to the selected embedding model. The first embedding can take several minutes. Keep the page open. When verification succeeds the wizard advances to the location step. If it reports a failure, check the indicated stage and [diagnostics](#logs) before retrying.

## Locations, watched folders and indexing {#folders}

Choose a Windows drive or share that Native can read. Verify the location, choose its root or a folder, and review include and exclude patterns. Save a sync schedule or choose **Skip for now**. Choose **Start index and continue**.

Open **Indexing** to see progress, inspect failed files, resume a stopped job or sync changes. Use **Folders** to manage watched paths and verify permissions. Search a distinctive phrase from a file after the job completes.

### Scheduled Sync

@include configure/watched-folders.md | Scheduled Sync

### Manual indexing and folder management

@include configure/watched-folders.md | Manual indexing and folder management

### Watching and indexing

@include configure/watched-folders.md | Watching and indexing

### Live file progress

@include configure/watched-folders.md | Live file progress

### Parsing and embedding capacity

@include configure/watched-folders.md | Parsing and embedding capacity

## Search and indexing diagnostics {#search}

Open **Index diagnostics** on the Console Dashboard. Search for a distinctive phrase from an indexed document, or look up the file by name or path. Complete document sign-in if prompted. Search results depend on the Windows access granted to the requesting identity. If a file is missing, check its watched folder, file filters and indexing result before changing model settings.

## Search performance and index health {#search-indexes}

Open **Indexing → Database search indexes** to see the state and build progress of each index. Search remains available during a build. If a row shows **failed**, read its message, correct the reported problem and select **Retry**. For a storage error, check the free space on the Windows disk that holds RokoRAG data.

Under **Recent search timings**, compare query embedding, database candidate search and Native authorization. Open **Latest requests** to see whether recent searches used an index. For slow authorization, check the Windows Native host and the storage backing the watched folders.

### Compare with exact search

@include operate/search-indexes.md | Compare with exact search

## Model providers, parsing and indexes {#models}

In **Pipeline Config**, open **AI Providers** to configure a cloud provider and its credential. Select an embedding deployment and its vector dimensions, or select a downloaded local FastEmbed model. Choose **Check credential**, add a model for the source and choose **Test connection**. To rotate a key, edit the source and replace its existing credential. Review extraction settings before indexing. A change to an existing index can require a rebuild.

- [Choose embedding settings](#embedding-models)
- [Configure document conversion](#document-conversion)
- [Understand chunking](#chunking)
- [Rebuild an index](#index-rebuilds)

## Embedding settings {#embedding-models}
@include configure/models/embedding-models.md

## Document conversion {#document-conversion}

### Docling runtime

@include configure/models/document-conversion.md | Docling runtime

### Audio transcription

@include configure/models/document-conversion.md | Audio transcription | To install or remove the audio service on an existing Linux

## Chunking {#chunking}
@include configure/models/chunking.md

## Index rebuilds {#index-rebuilds}
@include configure/models/index-rebuilds.md

## Start, stop and restart {#lifecycle}

Open **Start → RokoRAG → RokoRAG**. In Control, check the displayed status before choosing **Start RokoRAG** or stopping the application. Wait for **Running** before opening the Console. To restart, stop the installation and start it from Control. Closing a browser tab leaves indexing running.

## Update the Windows installation {#upgrade}

Create and verify a [backup export](#backups), then open the new Windows Setup bundle on the installation host. Review the source and target versions and the disk-space check. Allow Setup to prepare its recovery copy before migration. Reopen Setup if interrupted and follow the offered resume or recovery action. When the installation is ready, sign in and check the Dashboard version and an existing watched folder.

## Configure HTTPS and certificates {#certificates}

Use **Change settings** in Setup to change the Console hostname or certificate. Check that clients can resolve the name to the Windows host. After applying the change, open the new HTTPS address and verify the hostname and trust in the browser.

### Trust a generated certificate on a workstation

Obtain the public CA certificate from the installation administrator. Verify its identity before trusting it. On the client PC, import it into **Trusted Root Certification Authorities** and reopen the browser. Keep private keys on the host.

@include install/https.md | Windows (WSL Containers)

## Create backup exports {#backups}
@include operate/backup-exports.md | Windows installations

## Restore a backup {#restore}
@include @installer | Restore from backup | The physical recovery acceptance test

## Recover administrator sign-in {#recover}
@include @installer | Recover administrator sign-in | For release acceptance,

## Find diagnostic logs {#logs}

On the failed Install screen choose **Copy diagnostics** or **Save diagnostics**. If Setup was closed, reopen it and choose **Copy previous startup diagnostics** on **Check this PC**. Save the report before retrying.

Once signed in, open **Logs** in the Console for operational telemetry when monitoring is enabled. Use **Diagnostics** for the Native connection and **Indexing** for job and file outcomes. For missing audit events, see [Windows security audit](#audit).

## Windows security audit {#audit}
@include operate/audit.md

## Audit event reference {#audit-events}
@include reference/audit-events.md

## Connect chat clients {#connections}

For a Windows desktop on the same network, use [Claude Desktop](#claude-local) or [ChatGPT Desktop](#chatgpt-local). For a supported remote connection see [Claude through a tunnel](#claude-remote) or [ChatGPT through a tunnel](#chatgpt-remote). Check the available options in **Connections** for your installation mode. See [Personal sign-in](#personal-sign-in), [direct HTTPS](#direct-https) and [opening source documents](#document-links).

## Claude Desktop on Windows {#claude-local}
@include configure/chat-clients/claude-local.md

## ChatGPT Desktop on Windows {#chatgpt-local}
@include configure/chat-clients/chatgpt-local.md

## Claude remote connections {#claude-remote}
@include configure/chat-clients/claude-remote.md

## ChatGPT remote connections {#chatgpt-remote}
@include configure/chat-clients/chatgpt-remote.md

## Personal sign-in {#personal-sign-in}
@include configure/chat-clients/personal-sign-in.md

## Direct HTTPS connections {#direct-https}
@include configure/chat-clients/direct-https.md

## Opening source documents {#document-links}
@include configure/chat-clients/document-links.md

## Chat connection privacy {#privacy}

A cloud chat provider receives the question and the passages returned by search. A desktop connector can reach a local RokoRAG address while its AI provider still processes those passages in the cloud. Review who may connect, which Windows account can access the watched files and whether the selected embedding provider receives document text. In Personal mode, only approve a connection that you initiated.

## Uninstall {#uninstall}
@include @installer | Uninstall from Windows | Updates, repairs, and rollback
