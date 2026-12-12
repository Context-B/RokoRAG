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
