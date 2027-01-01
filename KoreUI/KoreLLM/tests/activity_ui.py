"""Run directly with Python, Jinja2 and Playwright. All browser requests are intercepted."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from jinja2 import Template
from playwright.sync_api import expect, sync_playwright


UI = Path(__file__).resolve().parents[2]
LLM = "https://inference.test/ui"
STACK = "https://dashboard.test/"


def activity(seconds, paused, cancelled):
    now = 1788436115
    width = {900: 15, 3600: 60, 21600: 300, 86400: 900, 604800: 3600}[seconds]
    base = dict(id=12, source="Agent", job="Summary", model="local", kind="chat", priority=1,
                queued=now - 85, started=now - 80, ended=None, status="running",
                input_tokens=None, output_tokens=None, prompt="not for display")
    waiting = dict(base, id=13, source="Docs", started=now - 85, priority=3,
                   status="cancelled" if cancelled else "waiting", ended=now if cancelled else None)
    expired = dict(waiting, id=11, status="expired", ended=now - 10)
    n = seconds // width
    return dict(now=now, start=now - seconds, width=width, load=[0.75] * n, waiting=[0.5] * n,
                demand=[1.25] * n, calls=[base, waiting, expired], active=[base],
                queue=[] if cancelled else [waiting], today=dict(calls=210, tokens=508, utilisation=0.4),
                paused=paused, models=dict(chat="local", decision="tiny"), provider="ollama",
                sources=[dict(source="All-time fixture", count=207, seconds=25, tokens=101)],
                concurrency=2, count=210, failed=1, tokens=508)


def run(page):
    writes, lists, errors = [], [], []
    details, delayed = [], []
    full_log = "Prompt:\n<img src=x onerror=alert(1)>\n" + "x" * 500 + "\nline" * 200 + "\nResponse:\nDone"
    finished = log_error = False
    page.on("pageerror", lambda error: errors.append(str(error)))
    config = dict(provider="ollama", base_url="http://localhost", chat_model="local",
                  decision_model="tiny", concurrency=2, max_output_tokens=131072, generation_timeout=900)
    paused = cancelled = offline = switching = reject_model = False
    discovery = "row"
    resident = []
    resident_error = False

    def fixture(route):
        nonlocal paused, cancelled
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        if path.startswith(("/static/", "/ui-elements/")):
            folder = "KoreLLM" if path.startswith("/static/korellm") else "KoreStack"
            file = UI / ("UIElements" + path.removeprefix("/ui-elements") if path.startswith("/ui-elements/") else folder + path)
            return route.fulfill(path=file) if file.is_file() else route.abort()
        if path == "/suite-config.js":
            if discovery == "agent" and url.hostname == "dashboard.test":
                return route.fulfill(status=404)
            return route.fulfill(content_type="application/javascript",
                                 headers={"Access-Control-Allow-Origin": "*"},
                                 body=f'window.__koreSuiteUrls = {json.dumps({"korellm": LLM, "korestack": STACK})};')
        if path == "/ui":
            return route.fulfill(path=UI / "KoreLLM/static/korellm/index.html")
        if path == "/":
            template = Template((UI / "KoreStack/static/stack/index.html").read_text(encoding="utf-8"))
            rows = [dict(url=LLM, slug="korellm", label="KoreLLM")] if discovery == "row" else []
            bootstrap = {"snapshot": {"services": rows}, "suiteUrls": {"koreagent": "https://agent.test/ui"}}
            return route.fulfill(content_type="text/html", body=template.render(
                service_rows=rows, bootstrap_json=json.dumps(bootstrap)))
        if path == "/api/activity":
            assert url.hostname == "inference.test"
            if offline:
                return route.fulfill(status=503, json={"detail": "Offline fixture"})
            seconds = int(parse_qs(url.query)["seconds"][0])
            data = activity(seconds, paused, cancelled)
            if switching:
                data["models"]["pending_chat"] = config["chat_model"]
            else:
                data["models"]["chat"] = config["chat_model"]
            return route.fulfill(json=data,
                                 headers={"Access-Control-Allow-Origin": "*"})
        if path.startswith("/api/calls/"):
            assert req.method == "GET"
            details.append(path)
            if path == "/api/calls/11":
                return route.fulfill(status=404)
            if path == "/api/calls/13":
                delayed.append(route)
                return
            assert path == "/api/calls/12"
            if log_error:
                return route.fulfill(status=503)
            return route.fulfill(json=dict(id=12, status="completed" if finished else "running",
                                           log=full_log if finished else "Partial"))
        if req.method != "GET":
            writes.append((req.method, path, req.post_data_json))
            if path == "/api/config":
                if reject_model:
                    return route.fulfill(status=409, json={"detail": "Provider busy"})
                config.update(req.post_data_json)
            if path == "/api/queue/pause":
                paused = req.post_data_json["paused"]
            if path == "/api/queue/13":
                cancelled = True
            if path.startswith("/api/models/"):
                resident[:] = [req.post_data_json["model"]] if path.endswith("preload") else []
            return route.fulfill(json={"ok": True})
        if path == "/api/config":
            return route.fulfill(json=config)
        if path == "/api/models/resident":
            if resident_error:
                return route.fulfill(status=502, json={"detail": "Provider offline"})
            return route.fulfill(json=dict(resident=resident))
        if path == "/api/models":
            lists.append(path)
            return route.fulfill(json=dict(models=["local", "small"], resident=resident))
        return route.abort()

    page.route("**/*", fixture)
    page.goto(LLM)
    expect(page.locator("#range")).to_have_value("86400")
    expect(page.locator("#bars > div")).to_have_count(96)
    expect(page.locator("#sources")).to_contain_text("207")
    expect(page.locator("#calls .track .running")).to_have_count(1)
    expect(page.locator("#calls tbody tr").last).to_contain_text("1m 15s")
    expect(page.locator("#queue button")).to_have_count(1)
    expect(page.locator("body")).not_to_contain_text("not for display")
    for seconds, bins in [(900, 60), (21600, 72), (86400, 96), (604800, 168)]:
        page.select_option("#range", str(seconds))
        expect(page.locator("#bars > div")).to_have_count(bins)
    page.hover("#plot")
    expect(page.locator("#tooltip")).to_contain_text("Total demand  1.25")
    assert not details
    expect(page.locator("#calls button")).to_have_count(3)
    dialog = page.get_by_role("dialog", name="Call #12")
    log = page.locator("#call-log")
    with page.expect_request("**/api/calls/13"):
        page.click("#call-13")
    expect(page.locator("#call-message")).to_contain_text("Loading")
    page.keyboard.press("Escape")
    expect(page.locator("#call-13")).to_be_focused()
    page.click("#call-12")
    expect(log).to_have_text("Partial")
    delayed.pop().fulfill(json=dict(id=13, status="waiting", log="Wrong call"))
    finished = True
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(dialog.locator("pre")).to_contain_text("Done")
    assert log.text_content() == full_log
    expect(log.locator("img")).to_have_count(0)
    page.set_viewport_size({"width": 375, "height": 810})
    assert log.evaluate("el => el.scrollHeight > el.clientHeight && el.scrollWidth <= el.clientWidth")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth && el.offsetWidth <= innerWidth")
    page.set_viewport_size({"width": 1280, "height": 720})
    count = len(details)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    log_error = True
    dialog.get_by_text("Refresh", exact=True).click()
    expect(dialog).to_contain_text("Refresh failed")
    assert len(details) == count + 1 and log.text_content() == full_log
    dialog.get_by_text("Close").click()
    expect(log).to_be_empty()
    page.click("#call-11")
    expect(page.locator("#call-message")).to_contain_text("No log available")
    expect(log).to_be_hidden()
    page.keyboard.press("Escape")
    page.click("#call-12")
    expect(dialog).to_contain_text("Could not load")
    log_error = False
    dialog.get_by_role("button", name="Refresh").click()
    expect(log).to_contain_text("Done")
    page.keyboard.press("Escape")
    chat = page.locator("select[name=chat_model]")
    expect(chat).to_have_value("local")
    expect(chat.locator("option")).to_have_count(2)
    decision = page.locator("select[name=decision_model]")
    expect(decision).to_have_value("tiny")
    expect(decision.locator("option")).to_have_text(["Not configured", "tiny", "local", "small"])
    assert lists == ["/api/models"]
    page.click("#pause")
    page.click("#kcui-confirm-cancel")
    assert not writes

    def accept(selector, method, path, payload):
        page.click(selector)
        with page.expect_response(lambda response: response.url.endswith(path) and response.request.method == method):
            page.click("#kcui-confirm-ok")
        assert writes[-1] == (method, path, payload)

    accept("#pause", "POST", "/api/queue/pause", {"paused": True})
    expect(page.locator("#state")).to_contain_text("P3–4 paused")
    page.click("#pause")
    page.keyboard.press("Escape")
    expect(page.locator("#kcui-confirm-dialog")).not_to_be_visible()
    assert len(writes) == 1
    accept("#queue button", "DELETE", "/api/queue/13", None)
    expect(page.locator("#queue button")).to_have_count(0)
    switching = True
    page.fill("[name=max_output_tokens]", "16384")
    chat.select_option("small")
    expect(page.locator("#pending-model")).to_contain_text("small")
    assert writes[-1] == ("PATCH", "/api/config", {"chat_model": "small"})
    expect(page.locator("[name=max_output_tokens]")).to_have_value("16384")
    switching = False
    page.click("#refresh")
    expect(page.locator("#pending-model")).to_be_hidden()
    expect(page.locator("#provider")).to_contain_text("Chat: small")
    reject_model = True
    chat.select_option("local")
    expect(page.locator("#config-message")).to_contain_text("Provider busy")
    expect(chat).to_have_value("small")
    reject_model = False
    decision.select_option("local")
    page.click("#list")
    expect(page.locator("#inventory")).to_be_visible()
    # External changes must update both the summary and actions without saving
    # or discarding the in-progress decision-model selection.
    expect(page.locator("#resident")).to_have_text("Loaded now: None")
    resident[:] = ["local", "externally-loaded"]
    expect(page.locator("#resident")).to_contain_text("externally-loaded")
    expect(page.locator("#inventory tbody tr:first-child button")).to_have_text("Unload")
    expect(page.locator("#provider")).to_contain_text("defaults · Chat: small")
    resident_error = True
    page.click("#refresh")
    expect(page.locator("#resident")).to_contain_text("Provider offline")
    expect(page.locator("#inventory")).to_have_attribute("inert", "")
    resident_error = False
    resident.clear()
    page.click("#refresh")
    expect(page.locator("#resident")).to_have_text("Loaded now: None")
    expect(page.locator("#inventory tbody tr:first-child button")).to_have_text("Preload")
    expect(page.locator("#inventory")).not_to_contain_text("externally-loaded")
    expect(decision).to_have_value("local")
    expect(chat).to_have_value("small")
    page.select_option("[name=concurrency]", "3")
    page.fill("[name=max_output_tokens]", "16384")
    page.fill("[name=generation_timeout]", "600")
    accept("#save", "PATCH", "/api/config", {"decision_model": "local", "concurrency": 3,
                                            "max_output_tokens": 16384, "generation_timeout": 600})
    expect(page.locator("#config-message")).to_have_text("Settings saved.")
    expect(decision).to_have_value("local")
    page.click("#list")
    for action in ["preload", "unload"]:
        accept("#inventory tbody tr:first-child button", "POST", "/api/models/" + action, {"model": "local"})
    page.goto("about:blank")
    with page.expect_request("**/api/activity?seconds=604800"):
        page.goto(LLM)
    expect(page.locator("#range")).to_have_value("604800")
    expect(page.locator("#bars > div")).to_have_count(168)
    offline = True
    page.click("#refresh")
    expect(page.locator("#error")).to_contain_text("Offline fixture")
    expect(page.locator("#pause")).to_be_disabled()
    page.set_viewport_size({"width": 375, "height": 810})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    offline = False
    for discovery in ["row", "dashboard", "agent"]:
        page.goto(STACK)
        expect(page.locator("#llm-url")).to_have_attribute("href", LLM)
        expect(page.locator("#llm-utilisation")).to_have_text("40.0%")
        expect(page.locator("[data-ollama-panel]")).to_have_count(0)
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL"))
        run(browser.new_page())
        browser.close()
