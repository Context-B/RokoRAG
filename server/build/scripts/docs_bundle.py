"""Combine RokoRAG documentation into one Markdown file for a chat assistant.

RokoRAG ships no in-product help. Users attach this single file to Claude or
ChatGPT, and docs/START-HERE.md tells the assistant how to guide them. The
bundle opens with START-HERE, the goal index and the glossary, so an assistant
reading from the top meets its instructions before any guide.

By default the bundle contains only those three files plus the guides they link
to. The goal index therefore decides what users receive: design records and
unreferenced pages stay out, and the file stays small enough for a chat client
to read whole instead of searching it in fragments. ``--all`` adds every
file under docs/, for comparison testing.

``--check`` writes nothing. It reports every relative link, in any Markdown
file of the repository, whose target file does not exist, and exits with
status 1 if it finds one. Run it after moving or renaming documentation.

Entry point: ``main()``, run from ``server`` as
``uv run python build/scripts/docs_bundle.py [--all | --check]``.

Side effects: reads Markdown files from the repository, runs ``git`` to record
the commit and list Markdown files, and (without ``--check``) writes
``server/.local/docs-bundle/rokorag-docs.md`` (ignored by git). Nothing is
published.
"""
import argparse
from datetime import date
import os
from pathlib import Path
import re
import subprocess

REPOSITORY = Path(__file__).resolve().parents[3]
OUTPUT = REPOSITORY / 'server/.local/docs-bundle/rokorag-docs.md'

# The assistant must read these before anything else; see the module docstring.
FIRST = ('docs/START-HERE.md', 'docs/how-can-i.md', 'docs/reference/terms.md')

# Inline Markdown links: captures the target up to an optional #anchor or
# title. External URLs are filtered out after matching.
LINK = re.compile(r']\(([^)#\s]+)(?:#[^)\s]*)?(?:\s+"[^"]*")?\)')


def linked_files(name, root=REPOSITORY):
    """Return repository-relative paths of Markdown files linked from ``name``.

    Relative links are resolved against the linking file's folder. External
    URLs, non-Markdown targets and links to missing files are ignored; the
    order is that of first appearance.
    """
    source = root / name
    found = []
    for target in LINK.findall(source.read_text(encoding='utf-8')):
        if '://' in target or target.startswith('mailto:') or not target.endswith('.md'):
            continue
        path = (source.parent / target).resolve()
        if path.is_file() and path.is_relative_to(root):
            relative = path.relative_to(root).as_posix()
            if relative not in found:
                found.append(relative)
    return found


def documentation_files(root=REPOSITORY, *, include_all=False):
    """Return repository-relative POSIX paths in bundle order.

    Default: the FIRST files, then every Markdown file they link to, in order
    of first appearance. Links inside those guides are not followed further,
    so a guide cannot pull unrelated pages into the bundle.

    include_all: the FIRST files, then the rest of docs/ sorted by path.

    A FIRST file that is missing raises FileNotFoundError, because a bundle
    without the assistant instructions misleads users.
    """
    for name in FIRST:
        if not (root / name).is_file():
            raise FileNotFoundError(name)
    ordered = list(FIRST)
    if include_all:
        candidates = [path.relative_to(root).as_posix() for path in sorted((root / 'docs').rglob('*.md'))]
    else:
        candidates = [linked for name in FIRST for linked in linked_files(name, root)]
    for name in candidates:
        if name not in ordered:
            ordered.append(name)
    return ordered


def markdown_files(root=REPOSITORY):
    """Return repository-relative paths of tracked and new, non-ignored Markdown files.

    Asking git rather than walking the tree skips virtual environments,
    node_modules, build output and local state, which hold third-party
    Markdown whose links are not ours to fix.
    """
    result = subprocess.run(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '--', '*.md'],
                            cwd=root, capture_output=True, text=True, check=True)
    return sorted({line.strip() for line in result.stdout.splitlines() if line.strip()})


def exists_exact(path, root=REPOSITORY):
    """True if ``path`` exists with exactly this letter case.

    Windows matches file names case-insensitively, but GitHub and Linux do
    not, so a link to ``NATIVE_PAIRING.md`` that works locally can be broken
    for everyone else. Paths outside the repository are only checked for
    existence.
    """
    path = Path(os.path.normpath(path))
    if not path.exists():
        return False
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return True
    current = root
    for part in parts:
        if part not in os.listdir(current):
            return False
        current = current / part
    return True


def broken_links(root=REPOSITORY):
    """Return (file, target) pairs for relative links whose target does not exist.

    Every relative link target is checked, not only Markdown: guides also link
    to source files as evidence. External URLs, mailto links and in-page
    anchors are skipped. Anchors after a file name are not validated.
    """
    broken = []
    for name in markdown_files(root):
        source = root / name
        if not source.is_file():
            continue  # Deleted in the working tree but still in the index.
        for target in LINK.findall(source.read_text(encoding='utf-8')):
            if '://' in target or target.startswith('mailto:'):
                continue
            if not exists_exact(source.parent / target, root):
                broken.append((name, target))
    return broken


def commit(root=REPOSITORY):
    """Return the short HEAD commit, or 'unknown' outside a git checkout."""
    try:
        result = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=root,
                                capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return 'unknown'
    return result.stdout.strip()


def bundle(files, root=REPOSITORY, *, source=None):
    """Return the combined Markdown text for ``files``.

    ``source`` describes where the files came from in the header, for example
    a release commit. By default it is the checkout's HEAD plus local changes,
    which is what a writer running this script locally has.

    Each file starts with a '===== FILE: path =====' line so references such as
    'claude-local.md › New setup' still identify the right file once the
    files are concatenated.
    """
    source = source or f'commit {commit(root)} (uncommitted changes included)'
    parts = [f'RokoRAG documentation bundle, generated {date.today().isoformat()} from {source}. '
             f'It contains {len(files)} files, '
             'each starting with a "===== FILE: path =====" line. Read the first file, '
             'docs/START-HERE.md, before answering.\n']
    for name in files:
        text = (root / name).read_text(encoding='utf-8').strip()
        parts.append(f'\n===== FILE: {name} =====\n\n{text}\n')
    return ''.join(parts)


def main(argv=None):
    """Write the bundle and report its location, size and contents."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument('--all', action='store_true', dest='include_all',
                        help='Include every file under docs/, not only those the goal index links to.')
    choice.add_argument('--check', action='store_true',
                        help='Report broken relative links in all Markdown files; write nothing.')
    args = parser.parse_args(argv)
    if args.check:
        broken = broken_links()
        for name, target in broken:
            print(f'{name}: {target}')
        print(f'{len(broken)} broken link(s).')
        raise SystemExit(1 if broken else 0)
    files = documentation_files(include_all=args.include_all)
    text = bundle(files)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(text, encoding='utf-8', newline='\n')
    size = len(text.encode('utf-8'))
    # Four bytes per token is a rough average for English Markdown, enough to
    # judge whether the file fits a chat client's attachment limits.
    print(f'Wrote {OUTPUT}')
    print(f'{size / 1024:,.0f} KB, about {size / 4000:,.0f}k tokens, {len(files)} files:')
    for name in files:
        print('  ' + name)


if __name__ == '__main__':
    main()
