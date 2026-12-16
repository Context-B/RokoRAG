"""Exercise first-index navigation with the browser confined to the Console origin.

Run the pytest case with Playwright and Chrome installed. It renders the shipped
template and serves repository assets through intercepted browser requests.
The test performs local file I/O and starts a browser without contacting services.
"""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape


def test_pipeline_test_posts_without_external_assets():
    """GIVEN external hosts are blocked WHEN an evaluator confirms the pipeline THEN the Console posts the wizard revision and shows the response."""
    playwright = pytest.importorskip("playwright.sync_api")
    console = Path(__file__).resolve().parents[1] / "console"
    templates = Environment(loader=FileSystemLoader(console / "templates"), autoescape=select_autoescape())
    review = templates.get_template("admin/first_index.html").render(
        step="review", revision=7, can_edit=True, choices={"route": "local_fastembed"},
    )
    external_hosts = []
    submissions = []

    def serve(route):
        """Serve the Console fixture, recording outbound dependencies and accepted wizard submissions."""
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != "console.test":
            external_hosts.append(url.netloc)
            route.abort()
        elif url.path.startswith("/static/"):
            asset = console / url.path.lstrip("/")
            if asset.is_file():
                route.fulfill(path=asset)
            else:
                route.fulfill(status=404)
        elif url.path == "/admin/first-index" and request.method == "POST":
            submissions.append(parse_qs(request.post_data))
            route.fulfill(content_type="text/html", body='<section id="first-index-page">Pipeline verified</section>')
        elif url.path == "/admin/first-index":
            route.fulfill(content_type="text/html", body=review)
        else:
            route.fulfill(status=404)

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.route("**/*", serve)
        page.goto("https://console.test/admin/first-index")
        page.get_by_role("button", name="Confirm and test pipeline").click()
        page.get_by_text("Pipeline verified").wait_for()
        assert [form["revision"] for form in submissions] == [["7"]]
        assert external_hosts == []


@pytest.mark.parametrize("finish", ["complete", "stop", "manual"])
def test_download_recovers_after_missed_poll(finish):
    """GIVEN a failed status request WHEN connectivity returns THEN Continue or Stop and Back work without a reload."""
    playwright = pytest.importorskip("playwright.sync_api")
    console = Path(__file__).resolve().parents[1] / "console"
    templates = Environment(loader=FileSystemLoader(console / "templates"), autoescape=select_autoescape())
    template = templates.get_template("admin/first_index.html")
    polls = []
    actions = []

    def serve(route):
        """Drop one wizard poll and serve later snapshots from a simulated local model job."""
        request = route.request
        path = urlsplit(request.url).path
        if path.startswith("/static/"):
            return route.fulfill(path=console / path.lstrip("/"))
        if path != "/admin/first-index":
            return route.abort()
        state = "downloading"
        if request.method == "POST":
            actions.append(parse_qs(request.post_data)["action"][0])
            if actions[-1] == "back":
                return route.fulfill(content_type="text/html", body='<section id="first-index-page">Select model</section>')
            state = "stopped"
        elif request.resource_type == "xhr":
            polls.append(request.url)
            if len(polls) == 1:
                if finish == "manual":
                    return route.abort()
                return route.fulfill(status=503, headers={"X-RokoRAG-Console-Error": "true"})
            state = "verifying" if finish == "stop" else "complete"
        route.fulfill(content_type="text/html", body=template.render(
            step="download", revision=7, can_edit=True, choices={}, download={"state": state}))

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="chrome")
        page = browser.new_page()
        # Allow several one-second poll intervals without waiting indefinitely on a stale panel.
        page.set_default_timeout(6000)
        page.route("**/*", serve)
        if finish == "manual":
            # Advance only through the first poll so the next GET requires a click.
            page.clock.install(time="2026-01-01T00:00:00Z")
            page.clock.pause_at("2026-01-01T00:01:00Z")
        page.goto("https://console.test/admin/first-index")
        if finish == "manual":
            page.clock.run_for(1100)
        page.get_by_text("Retrying automatically", exact=False).wait_for()
        if finish == "manual":
            page.get_by_role("button", name="Refresh status").click()
        if finish != "stop":
            page.locator('button[value="continue"]:enabled').wait_for()
            assert not page.get_by_text("Retrying automatically", exact=False).is_visible()
            assert not actions
        else:
            page.get_by_text("Verifying the model with a test embedding", exact=False).wait_for()
            page.get_by_role("button", name="Stop", exact=True).click()
            page.get_by_role("button", name="Back", exact=True).click()
            page.get_by_text("Select model").wait_for()
            assert actions == ["stop", "back"]
