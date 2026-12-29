import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

FAKE_SHARE_TOKEN = 'qa_only_' + 'B' * 35
WEB_HOST = '192.0.2.15'
NGINX_CONFIG = Path(__file__).resolve().parents[3] / 'frontend' / 'nginx.core.conf'


def docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(['docker', *arguments], capture_output=True, text=True, timeout=15, check=False)


@pytest.fixture
def nginx_probe(tmp_path: Path) -> Iterator[str]:
    image = os.getenv('ZHIHENG_TEST_NGINX_IMAGE')
    if not image:
        pytest.skip('Select an Nginx image for the isolated probe')
    config = tmp_path / 'nginx.conf'
    config.write_text(
        NGINX_CONFIG.read_text().replace('set $core_api http://api-proxy:19090;', 'set $core_api http://127.0.0.1:9;')
    )
    hosts = tmp_path / 'hosts'
    hosts.mkdir()
    (hosts / 'allowed.conf').write_text(f'default 1;\n"{WEB_HOST}|{WEB_HOST}" 0;\n"{WEB_HOST}|{WEB_HOST}:80" 0;\n')
    page = tmp_path / 'platform.html'
    page.write_text('<!doctype html><title>DAIP</title>')
    guide = tmp_path / 'guide'
    (guide / 'intro').mkdir(parents=True)
    (guide / 'intro/index.html').write_text('<!doctype html><title>Guide</title>')
    name = 'qa-daip-nginx-' + uuid4().hex
    try:
        started = docker(
            'run',
            '--detach',
            '--name',
            name,
            '--network',
            'none',
            '--read-only',
            '--tmpfs',
            '/var/cache/nginx',
            '--tmpfs',
            '/var/run',
            '--mount',
            f'type=bind,src={config},dst=/etc/nginx/conf.d/default.conf,readonly',
            '--mount',
            f'type=bind,src={hosts},dst=/etc/nginx/daip-hosts,readonly',
            '--mount',
            f'type=bind,src={page},dst=/usr/share/nginx/html/platform.html,readonly',
            '--mount',
            f'type=bind,src={guide},dst=/usr/share/nginx/html/guide,readonly',
            '--entrypoint',
            'nginx',
            image,
            '-g',
            'daemon off;',
        )
        assert started.returncode == 0, started.stderr
        syntax = docker('exec', name, 'nginx', '-t')
        (tmp_path / 'nginx-syntax.log').write_text(syntax.stdout + syntax.stderr)
        assert syntax.returncode == 0, syntax.stderr + docker('logs', name).stderr
        for _ in range(30):
            ready = request(name, '/platform.html')
            if 'HTTP/1.1 200' in ready:
                break
            time.sleep(0.02)
        assert 'HTTP/1.1 200' in ready, ready
        yield name
    finally:
        removed = docker('rm', '--force', name)
        assert removed.returncode == 0, removed.stderr
        assert docker('inspect', name).returncode != 0


def request(name: str, target: str, *, referer: str = '', host: str = WEB_HOST) -> str:
    arguments = ['exec', name, 'curl', '-sS', '-D', '-', '-o', '/dev/null', '--max-time', '3', '-H', 'Host: ' + host]
    if referer:
        arguments.extend(['-H', 'Referer: ' + referer])
    result = docker(*arguments, 'http://127.0.0.1' + target)
    return result.stdout + result.stderr


def test_nginx_share_headers_and_all_log_channels_hide_fake_tokens(nginx_probe: str, tmp_path: Path) -> None:
    response = request(nginx_probe, '/share/' + FAKE_SHARE_TOKEN + '?copy=' + FAKE_SHARE_TOKEN)
    request(nginx_probe, '/%73hare/' + FAKE_SHARE_TOKEN + '?copy=' + FAKE_SHARE_TOKEN)
    request(nginx_probe, '/qa-root/share/' + FAKE_SHARE_TOKEN)
    request(nginx_probe, '/api/shared/messages/' + FAKE_SHARE_TOKEN + '?copy=' + FAKE_SHARE_TOKEN)
    private_referer = 'http://qa/share/' + FAKE_SHARE_TOKEN + '?copy=' + FAKE_SHARE_TOKEN
    request(nginx_probe, '/api/models?ordinary=1', referer=private_referer)
    request(nginx_probe, '/platform.html', referer=private_referer)
    request(nginx_probe, '/api/models?ordinary=2', referer='http://qa/ordinary')
    captured = docker('logs', nginx_probe)
    output = captured.stdout + captured.stderr
    (tmp_path / 'nginx.log').write_text(output)
    (tmp_path / 'share-response-headers.log').write_text(response)
    assert FAKE_SHARE_TOKEN not in output, output
    assert 'GET /api/models?ordinary=1 HTTP/1.1' in output
    assert 'GET /api/models?ordinary=2 HTTP/1.1' in output
    assert 'http://qa/ordinary' in output
    assert 'connect() failed' in output and '502' in output
    assert 'Cache-Control: no-store' in response
    assert 'X-Robots-Tag: noindex' in response
    assert 'Referrer-Policy: no-referrer' in response


def test_nginx_http_security_headers_and_host_policy(nginx_probe: str) -> None:
    assert 'HTTP/1.1 200' in request(nginx_probe, '/', host=f'{WEB_HOST}:80')
    assert 'HTTP/1.1 421' in request(nginx_probe, '/', host='unknown.example')
    for path, status in (('/platform.html', '200'), ('/api', '404'), ('/api/models', '502')):
        response = request(nginx_probe, path)
        assert f'HTTP/1.1 {status}' in response
        assert 'Server: nginx\n' in response
        assert "Content-Security-Policy: base-uri 'self'; frame-ancestors 'none'; object-src 'none'" in response
        assert 'X-Frame-Options: DENY' in response
        assert 'X-Content-Type-Options: nosniff' in response
        assert 'X-Download-Options: noopen' in response
        assert 'X-Permitted-Cross-Domain-Policies: none' in response
        assert 'X-XSS-Protection: 0' in response
        assert response.count('Referrer-Policy: no-referrer') == 1


def test_default_api_docs_do_not_reach_the_app_or_frontend(nginx_probe: str) -> None:
    for path in ('/openapi.json', '/docs', '/redoc'):
        assert 'HTTP/1.1 404' in request(nginx_probe, path)


def test_guide_redirects_preserve_public_origin_and_cached_pages_revalidate(nginx_probe: str) -> None:
    for path in ('/guide', '/guide/intro'):
        headers = request(nginx_probe, path + '?v=2').lower().splitlines()
        assert f'location: {path}/?v=2' in headers
    for path in ('/guide/intro/', '/guide/intro/index.html?v=2'):
        headers = request(nginx_probe, path).lower()
        assert 'http/1.1 200' in headers
        assert 'cache-control: no-cache' in headers
        assert 'x-content-type-options: nosniff' in headers
