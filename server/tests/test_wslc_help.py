"""Verify the release-scoped Windows Help artifacts, publication, and offline reader.

Pytest uses disposable site directories. The browser cases intercept the public
host and use Chrome plus Playwright. They never publish or contact a live site.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

import pytest

SERVER = Path(__file__).resolve().parents[1]
GENERATOR = SERVER / "scripts/deployment/wslc_help.py"
INSTALLER = SERVER / "deployment/windows-installer/README.md"


def generate(root, version, docs=None):
    """Run the installer generator and return its self-contained Help directory."""
    pytest.importorskip("markdown")
    site = root / "site"
    subprocess.run([sys.executable, GENERATOR, "--docs", docs or SERVER.parent / "docs",
                    "--installer-guide", INSTALLER, "--version", version, "--output", site], check=True)
    return site


def publish(source, destination, version, mode):
    """Run the same local publication command as Pages and return the process result."""
    return subprocess.run([sys.executable, GENERATOR.with_name("publish_wslc_help.py"),
                           source, destination, version, mode], capture_output=True, text=True)


def test_release_correction_and_restore(tmp_path):
    """GIVEN two published versions WHEN one is corrected and restored THEN only its own topics change."""
    version = "1.2.3"
    first = generate(tmp_path / "first", version)
    adjacent = generate(tmp_path / "adjacent", "1.2.4")
    public = tmp_path / "pages"
    docs = tmp_path / "docs"
    shutil.copytree(SERVER.parent / "docs", docs)
    guide = docs / "wslc/guide.md"
    guide.write_text(guide.read_text(encoding="utf-8").replace("Keep the page open.", "Leave the review page open."), encoding="utf-8")
    correction = generate(tmp_path / "correction", version, docs)
    for source, release in [(first, version), (first, version), (adjacent, "1.2.4")]:
        publish(source, public, release, "initial").check_returncode()
    neighbor = public / "wslc/1.2.4/pipeline.json"
    unchanged = neighbor.read_bytes()
    assert publish(correction, public, version, "initial").returncode != 0
    publish(correction, public, version, "correction").check_returncode()
    current = public / "wslc" / version / "pipeline.json"
    assert "Leave the review page open" in current.read_text(encoding="utf-8")
    publish(first, public, version, "restore").check_returncode()
    assert current.read_bytes() == (first / "pipeline.json").read_bytes()
    assert neighbor.read_bytes() == unchanged
    assert all((current.parent / file.name).read_bytes() == file.read_bytes() for file in first.iterdir())


def test_placeholder_without_help_sources_or_renderer(tmp_path):
    """GIVEN excluded Help WHEN built without site packages THEN all entry points show only a local placeholder."""
    output = tmp_path / "help"
    subprocess.run([sys.executable, "-IS", GENERATOR.with_name("wslc_help_inventory.py"), output],
                   cwd=tmp_path, check=True)
    pages = {file.name for file in output.iterdir()}
    assert {"index.html", "recover.html", "pipeline.html", "restore.html"} <= pages
    assert all(file.endswith(".html") for file in pages)
    for file in output.iterdir():
        html = file.read_text(encoding="utf-8")
        assert "<main>No help</main>" in html
        assert "<script" not in html and "href=" not in html and "src=" not in html
    public = tmp_path / "pages"
    assert publish(output, public, "1.2.3", "initial").returncode != 0
    assert not (public / "wslc/1.2.3").exists()


def test_placeholder_opens_from_setup_and_console_without_network(tmp_path):
    """GIVEN excluded Help WHEN a user opens general, recovery or task Help THEN each page works locally."""
    playwright = pytest.importorskip("playwright.sync_api")
    output = tmp_path / "help"
    subprocess.run([sys.executable, "-IS", GENERATOR.with_name("wslc_help_inventory.py"), output], check=True)
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome")
        page = browser.new_page()
        requests = []

        def serve(route):
            """Serve only the requested fixture page and record any other browser request."""
            url = urlsplit(route.request.url)
            requests.append(route.request.url)
            if url.hostname == "console.test":
                route.fulfill(path=output / Path(url.path).name)
            elif url.scheme == "file":
                route.continue_()
            else:
                route.abort()

        page.route("**/*", serve)
        for topic in ("index", "recover", "restore"):
            filename = topic + ".html"
            for url in ((output / filename).as_uri(), "https://console.test/static/wslc-help/" + filename):
                requests.clear()
                page.goto(url + "#section")
                assert page.locator("body").inner_text() == "No help"
                assert all(request.split("#")[0] == url for request in requests)
        browser.close()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """Build a complete disposable guide for browser tests without modifying installed files."""
    return generate(tmp_path_factory.mktemp("help-reader"), "1.2.3")


@pytest.mark.parametrize("origin", ["windows", "console"])
def test_reader_selects_matching_topic_and_falls_back(site, origin):
    """GIVEN a Windows file or Console URL WHEN hosting fails or a correction exists THEN the matching section stays readable."""
    playwright = pytest.importorskip("playwright.sync_api")
    filename = "certificates.html"
    ref = "#trust-a-generated-certificate-on-a-workstation"
    start = ((site / filename).as_uri() if origin == "windows" else "https://console.test/static/wslc-help/" + filename) + ref
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome")
        for case in ("success", "dns", "404", "wrong version", "wrong topic", "slow"):
            page = browser.new_page()
            calls = []

            def respond(route):
                """Emulate the Console and Pages origins and keep slow connections outstanding."""
                url = urlsplit(route.request.url)
                if url.hostname == "console.test":
                    asset = site / Path(url.path).name
                    if asset.is_file():
                        route.fulfill(path=asset)
                    else:
                        route.fulfill(status=404)
                elif url.hostname == "context-b.github.io":
                    calls.append(url.path)
                    if case == "dns":
                        route.abort("namenotresolved")
                    elif case == "404":
                        route.fulfill(status=404)
                    elif case != "slow":
                        data = json.loads((site / "certificates.json").read_text(encoding="utf-8"))
                        data["title"] = "Corrected certificate instructions"
                        if case == "wrong version":
                            data["version"] = "9.9.9"
                        if case == "wrong topic":
                            data["topic"] = "recover"
                        route.fulfill(json=data, headers={"Access-Control-Allow-Origin": "*"})
                else:
                    route.continue_()

            page.route("**/*", respond)
            page.goto(start)
            if case == "success":
                page.get_by_text("RokoRAG 1.2.3 · Hosted guide").wait_for()
                assert page.locator("h1").inner_text() == "Corrected certificate instructions"
            else:
                if case == "slow":
                    page.wait_for_function("performance.getEntriesByType('resource').some(e => e.name.endsWith('certificates.json'))")
                assert page.locator("#source").inner_text() == "RokoRAG 1.2.3 · Packaged guide"
            assert calls == ["/RokoRAG/wslc/1.2.3/certificates.json"]
            assert page.locator(ref).is_visible() and page.url.endswith(ref)
            page.locator("#search").fill("restore")
            assert page.locator("nav li:visible").count() == 1
            page.close()
        browser.close()
