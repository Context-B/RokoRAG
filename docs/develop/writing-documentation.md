<!-- doc: id=develop.writing-documentation; audience=documentation writers; applies_to=RokoRAG pre-release; reviewed=2026-11-24 -->

# Writing RokoRAG documentation

Windows Setup, Control and the Console offer release-matched Help. Maintain the [Windows operator guide](../wslc/guide.md) and its included Markdown sources when a Windows procedure changes. People also read the documentation directly, or
attach the documentation bundle to a chat assistant that guides them. The same
pages serve both, so they are written for people in a structure an assistant
can follow.

## The rule

**Pages are written for people. Instructions about how an assistant should
behave live only in [START-HERE.md](../START-HERE.md).** Every visible sentence
in a guide must make sense to a person reading it alone.

## Hidden notes for the assistant

When a page needs a note that only an assistant should act on, put it in an HTML
comment that starts with `assistant:`:

```markdown
<!-- assistant: before guiding, establish which wizard step the Console shows. -->
```

GitHub does not display HTML comments; the documentation bundle keeps them.
Use them sparingly. Typical uses are other phrasings of a task ("Also asked
as") and questions the assistant should ask before guiding. Never put a fact a
person also needs only in a hidden note.

Page metadata goes in a first-line comment of the form
`<!-- doc: id=...; audience=...; applies_to=...; reviewed=YYYY-MM-DD -->`.

## Structure of a task guide

- Say what the guide is for and what it does not support.
- **Before you start:** conditions the reader can check, each with how to check
  it. Never ask the reader to "make sure" of something they cannot see.
- **Stages** under headings that match the screens or phases the reader sees.
- **Numbered steps** within a stage, one action each, starting with where it
  happens (Console, Claude Desktop, Windows Native host, Linux host). Use the
  exact button, menu and command text.
- Under a step, **You should see** for its visible result and **If…** lines
  for known failures, when they exist.
- A **Checkpoint** at the end of each stage: what the reader sees when the whole
  stage has worked.
- Repair, removal and troubleshooting in their own sections.

## Wording

- Use the names in [Terms](../reference/terms.md). Add new concepts there first.
- Describe current behaviour only. Removed features belong in release notes and
  the upgrade guide, not in task guides.
- Describe requirements by what the reader can see ("the Dashboard shows a
  **Chat clients** tile") rather than internal identifiers.

## Adding a task

Add an entry to [How can I…](../how-can-i.md): the question as the heading, a
hidden note with other phrasings, **Before you start, check**, **Follow** with
links to the stages, **You're done when**, **If something goes wrong** and
**What next**.

## Building and testing the bundle

From `server`, run:

```powershell
uv run python build/scripts/docs_bundle.py
```

It writes `server/.local/docs-bundle/rokorag-docs.md`, containing START-HERE,
How can I…, Terms and every guide they link to. Release builds generate the same
file from the release's commit and ship it in the Linux release as
`docs/rokorag-docs.md`.

After moving or renaming any documentation, run the link check, which also
catches links whose letter case differs from the file name:

```powershell
uv run python build/scripts/docs_bundle.py --check
``` Test each changed task twice:
once by following the guide yourself, and once by attaching the bundle to a chat
assistant and asking the task's question.
