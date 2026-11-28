"""The dashboard side, in a real browser against the demo stack (./demo/up.sh).

Runs only with SG_DASHBOARD=1 and Playwright installed:
    uv run --with playwright python -m playwright install chromium
    SG_DASHBOARD=1 uv run --with playwright python -m pytest tests/test_dashboard.py
SG_CHROMIUM=/usr/bin/chromium uses an installed Chromium instead.
"""

import json
import os
import re
import urllib.request
from pathlib import Path

import pytest

if os.environ.get("SG_DASHBOARD") != "1":
    pytest.skip("set SG_DASHBOARD=1 with the demo stack running", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

GUARD = os.environ.get("SG_GATE", "http://localhost:8000")
STATE = json.loads((Path(__file__).parent.parent / "demo" / ".state.json").read_text())
ENV = f"{GUARD}/project/{STATE['project']}/environment/{STATE['environment_key']}"
LINE = "[data-schema-guard]:visible"


def stored_default() -> str:
    req = urllib.request.Request(
        f"{GUARD}/api/v1/environments/{STATE['environment_key']}/featurestates/?feature_name=checkout_config",
        headers={"Authorization": f"Api-Key {STATE['master_api_key']}"})
    states = json.loads(urllib.request.urlopen(req, timeout=30).read())["results"]
    return next(s for s in states if not s.get("feature_segment") and not s.get("identity"))["feature_state_value"]


@pytest.fixture(scope="module")
def page():
    with sync_api.sync_playwright() as pw:
        exe = os.environ.get("SG_CHROMIUM")
        browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        p = browser.new_page(viewport={"width": 1440, "height": 900})
        p.goto(f"{GUARD}/login")
        p.locator("input[type=text]").first.fill(STATE["email"])
        p.locator("input[type=password]").fill(STATE["password"])
        p.get_by_role("button", name="Log in").click()
        p.wait_for_url(lambda u: "/login" not in u, timeout=30000)
        yield p
        browser.close()


def feature_id(name: str) -> int:
    req = urllib.request.Request(f"{GUARD}/api/v1/projects/{STATE['project']}/features/?search={name}",
                                 headers={"Authorization": f"Api-Key {STATE['master_api_key']}"})
    return next(f["id"] for f in json.loads(urllib.request.urlopen(req, timeout=30).read())["results"]
                if f["name"] == name)


def test_value_editor_checks_as_you_type_and_refusal_is_shown(page):
    before = stored_default()
    page.goto(f"{ENV}/features?feature={feature_id('checkout_config')}&tab=value")
    line = page.locator(LINE).first
    sync_api.expect(line).to_contain_text("✓ Matches the schema", timeout=20000)
    sync_api.expect(line).to_contain_text("currency: USD | EUR | INR")

    page.get_by_role("textbox").last.click()
    page.keyboard.press("Control+a")
    page.keyboard.type('{"currency": "GBP", "max_items": 10, "payment_methods": ["card"]}')
    sync_api.expect(line).to_contain_text("✗ currency: 'GBP' is not one of", timeout=10000)

    page.get_by_role("button", name="Update Feature Value").click()
    sync_api.expect(page.get_by_text("Schema Guard refused this change")).to_be_visible(timeout=10000)
    assert stored_default() == before


def test_identity_override_editor_is_checked_too(page):
    page.goto(f"{ENV}/users")
    page.get_by_text("priya").first.click()
    page.get_by_text("checkout_config").first.click()
    line = page.locator(LINE).first
    # Priya's stored value may be the bad one try.sh step 4 writes straight to Flagsmith; either way
    # the editor must show a verdict and the schema's rules.
    sync_api.expect(line).to_have_text(re.compile(r"^(✓ Matches the schema|✗ max_items)"), timeout=20000)
    sync_api.expect(line).to_contain_text("currency: USD | EUR | INR")
