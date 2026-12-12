"""Build release-matched Windows Help from the operator Markdown inventory.

Run this script with uv to render a directory of operator topics.
It reads only selected guides and reader assets and writes publishable files.
The generated reader itself needs no Python packages or web server.
"""
# /// script
# requires-python = ">=3.11"
# dependencies = ["Markdown==3.8.2"]
# ///
import argparse
import base64
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import markdown
from wslc_help_inventory import REQUIRED

ASSETS = Path(__file__).with_name("help_assets")
# Each top-level task carries a stable ID independently of its visible title.
TOPIC = re.compile(r"^## (.+?) \{#([a-z][a-z0-9-]*)\}\s*$", re.M)
INCLUDE = re.compile(r"^@include (.+)$", re.M)


def excerpt(path, section, stop):
    """Read a complete guide or the named Markdown heading subtree, optionally ending at a maintainer paragraph."""
    source = path.read_text(encoding="utf-8-sig")
    if section:
        match = re.search(r"^(#{1,6}) " + re.escape(section) + r"\s*$", source, re.M)
        if not match:
            raise ValueError(f"{path}: missing heading {section}")
        source = re.split(r"^#{1," + str(len(match[1])) + r"} ", source[match.end():], maxsplit=1, flags=re.M)[0]
    if stop:
        if stop not in source:
            raise ValueError(f"{path}: missing excerpt boundary {stop}")
        source = source.split(stop, 1)[0]
    # Assistant-only notes and the original page title are not part of reader content.
    source = re.sub(r"<!--.*?-->", "", source, flags=re.S).lstrip()
    return re.sub(r"\A# [^\n]+\n", "", source)


def build(docs, installer, version, output):
    """Render validated Markdown topics into an empty site directory for embedding in the installer."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected the numeric Windows installer version")
    guide = docs / "wslc/guide.md"
    pieces = TOPIC.split(guide.read_text(encoding="utf-8"))
    topics = {}
    sources = {(docs / path).resolve(): topic for path, topic in {
        "configure/administrator-sign-in.md": "sign-in", "security/deployment-choices.md": "privacy",
        "install/https.md": "certificates"}.items()}
    for title, topic, body in zip(pieces[1::3], pieces[2::3], pieces[3::3]):
        if topic in topics:
            raise ValueError(f"Duplicate topic {topic}")
        topics[topic] = (title, body)
        for spec in INCLUDE.findall(body):
            name = spec.split(" | ")[0]
            if name != "@installer":
                sources[(docs / name).resolve()] = topic
    if missing := REQUIRED - topics.keys():
        raise ValueError(f"Missing required topics: {sorted(missing)}")
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"Choose an empty output directory: {output}")
    output.mkdir(parents=True, exist_ok=True)
    anchors = {}
    links = []
    rendered = {}
    hosted = {}
    for topic, (title, body) in topics.items():
        # Retain the original directory when resolving links and illustrations in excerpts.
        parts = INCLUDE.split(body)
        article = ET.Element("article")
        for index, part in enumerate(parts):
            source = guide
            if index % 2:
                name, *bounds = (field.strip() for field in part.split("|"))
                source = installer if name == "@installer" else docs / name
                part = excerpt(source, *(bounds + [None, None])[:2])
            markup = markdown.markdown(part, extensions=["tables", "fenced_code", "toc"], output_format="xhtml")
            fragment = ET.fromstring("<div>" + markup.replace("&nbsp;", "&#160;") + "</div>")
            for link in fragment.iter("a"):
                href = link.attrib["href"]
                url = urlsplit(href)
                if url.scheme == "https":
                    continue
                target = topic
                anchor = url.fragment
                if url.path:
                    target = sources.get((source.parent / url.path).resolve())
                elif source == guide and anchor in topics:
                    target, anchor = anchor, ""
                if not target or url.scheme or url.netloc:
                    raise ValueError(f"{source}: unmapped link {href}")
                links.append((topic, target, anchor))
                link.set("href", target + ".html" + ("#" + anchor if anchor else ""))
            for img in fragment.iter("img"):
                path = (source.parent / img.attrib["src"]).resolve()
                if not path.is_relative_to(docs.resolve()) or path.suffix.lower() not in {".jpg", ".png", ".webp"}:
                    raise ValueError(f"{source}: expected a packaged raster illustration")
                content = path.read_bytes()
                asset = sha256(content).hexdigest() + path.suffix.lower()
                (output / asset).write_bytes(content)
                img.set("src", asset)
            article.extend(fragment)
        anchors[topic] = [el.get("id") for el in article.iter() if el.get("id")]
        if len(set(anchors[topic])) != len(anchors[topic]):
            raise ValueError(f"{topic}: duplicate section anchor")
        rendered[topic] = ET.tostring(article, encoding="unicode", method="html")
        # Include illustrations with the hosted article so the two-second lookup
        # also covers images introduced by an online documentation correction.
        for img in article.iter("img"):
            asset = output / img.attrib["src"]
            mime = {".jpg": "jpeg", ".png": "png", ".webp": "webp"}[asset.suffix]
            img.set("src", f"data:image/{mime};base64," + base64.b64encode(asset.read_bytes()).decode("ascii"))
        hosted[topic] = ET.tostring(article, encoding="unicode", method="html")
    for origin, target, anchor in links:
        if anchor and anchor not in anchors[target]:
            raise ValueError(f"{origin}: missing {target}#{anchor}")
    toc = "".join(f'<li><a href="{key}.html">{escape(title)}</a></li>' for key, (title, _) in topics.items())
    for key, (title, _) in topics.items():
        data = dict(version=version, platform="wslc", topic=key, title=title, article=hosted[key])
        (output / f"{key}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        html = (ASSETS / "page.html").read_text(encoding="utf-8")
        for marker, value in {"VERSION": version, "TOPIC": key, "TITLE": escape(title), "TOC": toc,
                              "ARTICLE": rendered[key]}.items():
            html = html.replace("{{" + marker + "}}", value)
        (output / f"{key}.html").write_text(html, encoding="utf-8")
    for name in ("reader.js", "reader.css"):
        shutil.copyfile(ASSETS / name, output / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docs", type=Path, required=True)
    parser.add_argument("--installer-guide", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.docs, args.installer_guide, args.version, args.output)
