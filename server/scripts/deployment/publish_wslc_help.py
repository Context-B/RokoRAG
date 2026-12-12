"""Install one reviewed Windows Help directory into a local GitHub Pages staging tree.

publish checks the topic identities and public file names before
replacing a single numeric version directory. It performs local file I/O only.
The workflow serializes publication and commits the result before deployment.
"""
import argparse
import shutil
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import tempfile

from wslc_help_inventory import REQUIRED


class Sections(HTMLParser):
    """Collect section IDs from generated article HTML for deep-link compatibility checks."""

    def __init__(self):
        super().__init__()
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        """Record a section ID if present on this start tag."""
        self.ids.update(value for key, value in attrs if key == "id")


def load_topics(directory, version):
    """Read topic records, validating the version, platform and matching reader pages."""
    topics = {}
    for file in directory.glob("*.json"):
        topic = json.loads(file.read_text(encoding="utf-8"))
        if (topic["version"], topic["platform"], topic["topic"]) != (version, "wslc", file.stem):
            raise ValueError(f"Unexpected topic identity in {file.name}")
        if not (directory / file.with_suffix(".html").name).is_file():
            raise ValueError(f"Missing reader page for {file.stem}")
        sections = Sections()
        sections.feed(topic["article"])
        topics[file.stem] = sections.ids
    if missing := REQUIRED - topics.keys():
        raise ValueError(f"Missing required topics: {sorted(missing)}")
    return topics


def publish(source, root, version, mode):
    """Stage a guide directory for initial publication, correction or restoration of a saved edition."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected a numeric installer version")
    parent = root / "wslc"
    target = parent / version
    if root.is_symlink() or parent.is_symlink() or target.is_symlink():
        raise ValueError("Help publication requires ordinary directories")
    if mode != "initial" and not target.exists():
        raise ValueError("Correction and restore require an existing version")
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as temporary:
        stage = Path(temporary) / "site"
        stage.mkdir()
        for file in source.iterdir():
            if (file.is_symlink() or not file.is_file() or
                    not re.fullmatch(r"(?:[a-z0-9-]+\.(?:html|json)|reader\.(?:css|js)|[a-f0-9]{64}\.(?:jpg|png|webp))", file.name)):
                raise ValueError(f"Unexpected Help file: {file.name}")
            shutil.copyfile(file, stage / file.name)
        for asset in ("reader.css", "reader.js"):
            if not (stage / asset).is_file():
                raise ValueError(f"Missing reader asset: {asset}")
        topics = load_topics(stage, version)
        if target.exists():
            if mode == "initial":
                # Retry the same edition after a Pages outage, even after the site commit was pushed.
                if ({file.name for file in stage.iterdir()} == {file.name for file in target.iterdir()}
                        and all(file.read_bytes() == (target / file.name).read_bytes() for file in stage.iterdir())):
                    print(f"Verified existing identical edition at wslc/{version}/")
                    return
                raise ValueError("Use correction to replace a published version")
            if mode == "correction":
                previous = load_topics(target, version)
                for topic, anchors in previous.items():
                    if topic not in topics or not anchors <= topics[topic]:
                        raise ValueError(f"Correction removes an existing topic or anchor: {topic}")
            target.rename(Path(temporary) / "previous")
        try:
            stage.rename(target)
        except OSError:
            previous = Path(temporary) / "previous"
            if previous.exists():
                previous.rename(target)
            raise
    print(f"Staged {len(topics)} topics under wslc/{version}/")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("version")
    parser.add_argument("mode", choices=["initial", "correction", "restore"])
    publish(**vars(parser.parse_args()))
