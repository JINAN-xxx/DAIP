"""Verify the static guide without logging in or connecting to a platform."""

import subprocess
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import unquote, urljoin

from playwright.sync_api import expect, sync_playwright

GUIDE = Path(__file__).resolve().parents[2] / 'public/guide'


class HelpSite(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def check_articles(browser, hub, width):
    page = browser.new_page(viewport={'width': width, 'height': 920})
    page.set_default_timeout(4000)
    if width < 760:
        # Simulate an HTTP LAN origin without navigator.clipboard.
        page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('requestfailed', lambda request: errors.append(request.url))
    page.goto(hub)
    links = page.locator('.tour-directory a').evaluate_all('links => links.map(a => a.href)')
    assert len(set(links)) == 7
    step_count = 0
    captured = set()
    samples = set()
    for url in links:
        page.goto(url)
        tabs = page.get_by_role('tab')
        step_count += tabs.count()
        for index in range(tabs.count()):
            if index:
                page.locator('.tour-next').click()
            expect(tabs.nth(index)).to_have_attribute('aria-selected', 'true')
            step = page.get_by_role('tabpanel')
            expect(step).to_have_count(1)
            for summary in step.locator('details > summary').all():
                summary.click()
            for link in step.locator('.tour-image').all():
                image = link.locator('img')
                image.evaluate('node => node.decode()')
                assert image.evaluate('node => node.naturalWidth === Number(node.getAttribute("width"))')
                captured.add(image.get_attribute('src'))
                link.click()
                dialog = page.get_by_role('dialog')
                expect(dialog).to_be_visible()
                dialog.locator('img').evaluate('node => node.decode()')
                expect(dialog.locator('img')).to_have_attribute('alt', image.get_attribute('alt'))
                dialog.locator('.tour-tools button').first.click()
                page.keyboard.press('Escape')
                expect(dialog).to_be_hidden()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (url, width)
            for copy in step.locator('.tour-prompt button').all():
                copy.click()
                expect(copy).to_have_text('已复制')
        for link in page.locator('.tour-downloads a').all():
            with page.expect_download() as download:
                link.click()
            saved = download.value
            original = GUIDE / 'assets/tutorials' / saved.suggested_filename
            assert saved.path().read_bytes() == original.read_bytes()
            samples.add(saved.suggested_filename)
        tabs.last.press('Home')
        expect(tabs.first).to_have_attribute('aria-selected', 'true')
        tabs.first.press('ArrowRight')
        page.get_by_role('button', name='上一步').click()
        expect(tabs.first).to_have_attribute('aria-selected', 'true')
        tabs.first.press('End')
        destination = page.locator('.tour').get_attribute('data-finish')
        assert destination
        page.locator('.tour-next').click()
        expected_url = urljoin(url, destination)
        page.wait_for_url(lambda candidate, dest=expected_url: unquote(candidate) == dest)
        target = unquote(destination.split('#')[-1])
        expect(page.locator(f'[id="{target}"]')).to_be_visible()
    assert step_count == 27 and len(captured) == 29 and len(samples) == 4
    assert not errors, errors
    page.close()
    print(f'{width}px: {len(links)} guides, {step_count} steps, {len(captured)} screenshots, {len(samples)} downloads')


def check_navigation(browser, base):
    """Follow the static table of contents and verify every chapter's actual page turns."""
    page = browser.new_page()
    page.set_default_timeout(4000)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('response', lambda response: errors.append(response.url) if response.status >= 400 else None)
    hub = base + '/intro/index.html?v=2'
    page.goto(hub)
    expect(page.get_by_role('heading', level=1)).to_have_text('平台使用指南')
    expect(page.locator('.product-link')).to_have_attribute('href', '../index.html?v=2')
    page.locator('.start-links a').first.click()
    for step in ('chat-file', 'chat-result'):
        page.locator('.tour-next').click()
        expect(page.get_by_role('tabpanel')).to_have_id(step)
    page.go_back()
    expect(page.get_by_role('tabpanel')).to_have_id('chat-file')
    page.go_forward()
    expect(page.get_by_role('tabpanel')).to_have_id('chat-result')
    page.get_by_role('link', name='使用指南首页').click()
    expect(page).to_have_url(hub)
    groups = page.locator('.nav-group').evaluate_all(
        'groups => groups.map(g => [...g.querySelectorAll("a")].map(a => a.href))'
    )
    articles = [url for group in groups for url in group]
    assert len(groups) == 6 and len(set(articles)) == len(articles) == 28
    assert page.locator('#directory a').evaluate_all('links => links.map(a => a.href)') == articles
    total = 0
    for group in groups:
        for position, url in enumerate(group):
            page.goto(url)
            expect(page.locator('.doc-menu a[aria-current=page]')).to_be_visible()
            assert page.locator('.doc-menu a[aria-current=page]').evaluate('el => el.href') == url
            assert page.locator('.doc-menu nav a').evaluate_all('links => links.map(a => a.href)') == [hub, *articles]
            for name, offset in [('prev', -1), ('next', 1)]:
                edge = page.locator(f'.page-nav [rel="{name}"]')
                if 0 <= position + offset < len(group):
                    assert edge.evaluate('el => el.href') == group[position + offset]
                    total += 1
                else:
                    expect(edge).to_have_count(0)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), url
            page.set_viewport_size({'width': 390, 'height': 844})
            expect(page.locator('.doc-menu')).not_to_have_attribute('open', '')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), url
            page.locator('.doc-menu > summary').click()
            expect(page.locator('.doc-menu a[aria-current=page]')).to_be_visible()
            page.set_viewport_size({'width': 1280, 'height': 900})
    for old, new in [
        ('guide/model-trials.html', 'intro/models.html#verify'),
        ('guide/usage.html', 'intro/index.html'),
        ('guide/knowledge-retrieval.html', 'intro/knowledge.html#kb-query'),
        ('guide/knowledge-sharing.html', 'intro/knowledge.html#kb-share'),
        ('developers/developer-keys.html#dev-grants', 'developers/index.html#dev-grants'),
        ('mechanisms/execution-admission.html#身份与来源', 'developers/model-provider-usage.html#身份与来源'),
    ]:
        page.goto(base + '/' + old)
        expected = base + '/' + new.replace('.html', '.html?v=2')
        page.wait_for_url(lambda url, dest=expected: unquote(url) == dest)
        if '#' in new:
            expect(page.locator('[id="' + new.split('#')[-1] + '"]')).to_be_visible()
    assert not errors, errors
    page.close()
    print(f'Navigation: {len(articles) + 1} topics, {total} chapter links verified')


def main():
    subprocess.run([sys.executable, str(GUIDE.parents[1] / 'tools/guide.py'), '--check'], check=True)
    with (
        ThreadingHTTPServer(('127.0.0.1', 0), partial(HelpSite, directory=str(GUIDE))) as site,
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        Thread(target=site.serve_forever, daemon=True).start()
        try:
            base = f'http://127.0.0.1:{site.server_port}'
            check_navigation(browser, base)
            for width in (1440, 390):
                check_articles(browser, base + '/intro/index.html?v=2', width)
            page = browser.new_page()
            page.goto(base + '/intro/models.html#register')
            expect(page.get_by_role('tabpanel')).to_have_id('register')
            page.close()
            page = browser.new_page()
            page.goto(base + '/guide/agent-configuration.html#api-example')
            expect(page.get_by_role('tabpanel')).to_have_id('agent-api')
            page.locator('#api-example a').click()
            expect(page).to_have_url(base + '/developers/agent-api.html?v=2#api-example')
            expect(page.locator('.tour-code').first).to_be_visible()
            page.goto(base + '/guide/agent-configuration.html#agent-debug')
            page.get_by_role('link', name='第 7 步', exact=True).click()
            expect(page.get_by_role('tabpanel')).to_have_id('agent-publish')
            page.reload()
            expect(page.get_by_role('tabpanel')).to_have_id('agent-publish')
            page.close()
            page = browser.new_page(java_script_enabled=False)
            page.goto(base + '/guide/model-trials.html')
            page.wait_for_url(base + '/intro/models.html?v=2#verify')
            expect(page.locator('.tour-step:visible')).to_have_count(3)
            page.goto(base + '/guide/agent-configuration.html')
            expect(page.locator('.tour-step:visible')).to_have_count(8)
            page.goto(base + '/intro/quick-start.html')
            expect(page.locator('.tour-step:visible')).to_have_count(3)
            page.close()
        finally:
            site.shutdown()
            browser.close()


if __name__ == '__main__':
    main()
