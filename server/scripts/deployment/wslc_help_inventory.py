"""Stable Windows Help topic IDs shared by package and publication validation.

REQUIRED enumerates the supported operator topics. Importing performs no I/O.
"""
# Explicit IDs let older readers resolve corrections and reject accidental topic removal.
REQUIRED = set("""index install sign-in recover pipeline models folders search search-indexes logs lifecycle
upgrade certificates backups restore uninstall connections audit audit-events privacy
claude-local chatgpt-local claude-remote chatgpt-remote personal-sign-in direct-https
document-links embedding-models document-conversion chunking index-rebuilds""".split())

def write_placeholder(directory):
    """Write a script-free No help page at every supported entry point in a fresh installer directory."""
    directory.mkdir(parents=True, exist_ok=False)
    page = '<!doctype html><html lang="en"><meta charset="utf-8"><title>No help</title><main>No help</main></html>'
    for topic in REQUIRED:
        (directory / f"{topic}.html").write_text(page, encoding="utf-8")


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Package static placeholder Help without the renderer or guide sources.")
    parser.add_argument("directory", type=Path)
    write_placeholder(parser.parse_args().directory)
