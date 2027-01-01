"""Offline Playwright regression check. Set BROWSER_CHANNEL=msedge to use Edge."""

import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


UI = Path(__file__).resolve().parents[2]


def serve(route):
    path = urlsplit(route.request.url).path
    if path == "/":
        route.fulfill(content_type="text/html", body='<div id="topbar"></div><div id="app-bar"></div>')
    elif path == "/stack.js":
        route.fulfill(path=UI / "KoreStack/static/stack/stack.js", content_type="text/javascript")
    elif path.startswith("/ui-elements/assets/js/"):
        route.fulfill(path=UI / "UIElements/assets/js" / Path(path).name, content_type="text/javascript")
    else:
        route.abort()


def check_icons():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page    = browser.new_page()
        page.route("**/*", serve)
        page.goto("http://suite.test/")
        page.evaluate("""async () => {
          const ui = await import('/ui-elements/assets/js/chrome.js');
          for (const key of Object.keys(ui.SUITE_ICONS)) {
            document.body.insertAdjacentHTML('beforeend',
              `<div data-service-card="${key}"><span class="service-banner-icon"></span></div>`);
          }
        }""")
        page.add_script_tag(url="/stack.js")
        page.wait_for_function("typeof window._refreshTopbar === 'function'")
        paths = page.evaluate("""async () => {
          const ui = await import('/ui-elements/assets/js/chrome.js');
          const paths = {};
          const mask = selector => document.querySelector(selector + ' .kcui-icon').style.maskImage;
          for (const key of Object.keys(ui.SUITE_ICONS)) {
            ui.initServiceShell({
              currentService: key,
              topbarOptions: { services: [{ key, label: key, path: '/' }] },
              appBarOptions: { brandLabel: key, brandIcon: 'koreagent' },
            });
            const path = new URL(document.querySelector('link[rel=icon]').href).pathname;
            for (const selector of [`[data-service-card="${key}"]`, '.ktopbar-item', '.kappbar-brandmark']) {
              const actual = mask(selector);
              if (actual !== `url("${path}")`) {
                throw Error(`${key} mismatch in ${selector}: ${actual} vs ${path}`);
              }
            }
            paths[key] = path;
          }
          ui.initKoreDataShell({ section: 'feeds' });
          if (!mask('.kappbar-brandmark').includes(paths.korefeed)) throw Error('KoreFeed brand');
          if (!mask('.ktopbar-item.is-active').includes(paths.koredata)) throw Error('KoreData navigation');
          return paths;
        }""")
        browser.close()

    assert paths["koreagent2"] != paths["koreagent"]
    assert paths["koredirect"] == paths["koretex"]
    assert paths["koredatagateway"] == paths["koredata"]
    for path in paths.values():
        assert (UI / "UIElements" / path.removeprefix("/ui-elements/")).is_file(), path
    print(f"Checked {len(paths)} icon keys across cards, navigation, app bars and browser tabs.")


if __name__ == "__main__":
    check_icons()
