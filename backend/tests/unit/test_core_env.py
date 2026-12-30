"""Deployment templates, fresh instance generation and safe upgrades."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / 'deploy/core/.env.core.example'


def deploy(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ['bash', 'deploy.sh', '--env-file', str(config), *args],
        cwd=ROOT,
        env={k: v for k, v in os.environ.items() if not k.startswith(('CORE_', 'COMPOSE_'))},
        capture_output=True,
        text=True,
        check=False,
    )


def assignments(content: str) -> dict[str, str]:
    return dict(re.findall(r'^(CORE_\w+)=(.*)$', content, re.MULTILINE))


def test_template_documents_compose_inputs() -> None:
    # The wrappers set these paths for the selected working copy.
    internal = {'CORE_ENV_FILE', 'CORE_SOURCE_ROOT', 'CORE_SOURCE_PROXY_CONFIG'}
    files = (
        'compose.yaml',
        'compose.acr.yaml',
        'deploy/core/compose.yaml',
        'deploy/core/compose.https.yaml',
        'deploy/core/compose.source.yaml',
    )
    names = {name for path in files for name in re.findall(r'\$\{(CORE_\w+)', (ROOT / path).read_text())}
    documented = set(re.findall(r'^(?:# *)?(CORE_\w+)=', TEMPLATE.read_text(), re.MULTILINE))
    assert names - internal == documented


def test_init_uses_template_and_fresh_credentials(tmp_path: Path) -> None:
    config = tmp_path / 'path with spaces' / 'instance.env'
    result = deploy(config, 'init')
    assert result.returncode == 0, result.stderr
    original = config.read_text()
    values = assignments(original)
    assert values.keys() == assignments(TEMPLATE.read_text()).keys()
    assert values['CORE_BOCHA_API_KEY'] == ''
    assert values['CORE_WEB_SEARCH_TIMEOUT_SECONDS'] == '15'
    assert values['CORE_MCP_ALLOWED_ENDPOINTS'] == '[]'
    assert values['CORE_COOKIE_SECURE'] == 'false'
    assert values['CORE_ALLOWED_ORIGINS'] == '["http://127.0.0.1:19080"]'
    assert values['CORE_SANDBOX_URL'] == 'http://host.docker.internal:19192'
    assert values['CORE_DB_PASSWORD'] != values['CORE_REDIS_PASSWORD']
    assert values['CORE_FILES_ROOT_USER'] != values['CORE_FILES_ACCESS_KEY']
    Fernet(values['CORE_CREDENTIAL_KEY'])
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert deploy(config, 'init').returncode != 0
    assert config.read_text() == original
    assert deploy(config, 'sync-env').returncode == 0
    assert config.read_text() == original


def test_sync_preserves_legacy_instance_and_reports_only_names(tmp_path: Path) -> None:
    config = tmp_path / 'existing.env'
    original = (
        b'# Custom production settings\r\nCORE_DB_PASSWORD=private_database_value\r\n'
        b'export CORE_WEB_PORT=80\r\nCORE_CUSTOM_FLAG=keep\r\nCORE_GRAPH_DATABASE_URL=\r\n'
        b'CORE_PROVIDER_IDLE_TIMEOUT_SECONDS=72\r\nCORE_BOCHA_API_KEY="private_search_value"'
    )
    config.write_bytes(original)
    preview = deploy(config, 'check-env')
    assert preview.returncode == 0 and config.read_bytes() == original
    assert 'CORE_WEB_SEARCH_TIMEOUT_SECONDS' in preview.stdout
    assert 'CORE_BOCHA_API_KEY' not in preview.stdout
    result = deploy(config, 'sync-env')
    assert result.returncode == 0, result.stderr
    saved = config.read_bytes()
    assert saved.startswith(original + b'\r\n')
    assert saved.count(b'CORE_BOCHA_API_KEY=') == 1 and saved.count(b'CORE_WEB_PORT=') == 1
    assert saved.count(b'CORE_GRAPH_DATABASE_URL=') == 1
    assert b'CORE_WEB_SEARCH_TIMEOUT_SECONDS=15\r\n' in saved
    assert b'CORE_MCP_ALLOWED_ENDPOINTS=[]\r\n' in saved
    for name in ('COMPOSE_PROJECT', 'DB_NAME', 'FILES_BUCKET', 'CREDENTIAL_KEY', 'WORKER_QUEUE', 'WEB_BIND'):
        assert f'CORE_{name}='.encode() not in saved
    for output in (preview, result):
        assert 'private_' not in output.stdout + output.stderr
    assert deploy(config, 'sync-env').returncode == 0 and config.read_bytes() == saved


def test_blank_keys_are_reported_and_never_rotated(tmp_path: Path) -> None:
    config = tmp_path / 'existing.env'
    config.write_text('CORE_CREDENTIAL_KEY=""\nCORE_BOCHA_API_KEY= # not configured\n')
    result = deploy(config, 'sync-env')
    assert result.returncode == 0
    assert 'CORE_CREDENTIAL_KEY 为空' in result.stdout
    assert '工作空间联网搜索未配置' in result.stdout
    assert config.read_text().startswith('CORE_CREDENTIAL_KEY=""\nCORE_BOCHA_API_KEY= # not configured\n')
    assert config.read_text().count('CORE_BOCHA_API_KEY=') == 1


def test_duplicate_keys_do_not_trigger_a_partial_upgrade(tmp_path: Path) -> None:
    config = tmp_path / 'existing.env'
    original = 'CORE_BOCHA_API_KEY=private_old\nexport CORE_BOCHA_API_KEY=private_new\n'
    config.write_text(original)
    result = deploy(config, 'sync-env')
    assert result.returncode != 0 and 'CORE_BOCHA_API_KEY' in result.stderr
    assert 'private_' not in result.stdout + result.stderr
    assert config.read_text() == original


@pytest.mark.parametrize('flags', [[], ['--acr']])
def test_optional_settings_preserve_effective_compose_defaults(tmp_path: Path, flags: list[str]) -> None:
    try:
        subprocess.run(['docker', 'compose', 'version'], capture_output=True, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pytest.skip('Docker Compose v2 required for effective configuration comparison')
    config = tmp_path / 'existing.env'
    assert deploy(config, 'init').returncode == 0
    values = assignments(config.read_text())
    # Existing installations may rely on Compose defaults and the old project name.
    required = set(re.findall(r'\$\{(CORE_\w+):\?', (ROOT / 'deploy/core/compose.yaml').read_text()))
    config.write_text(''.join(f'{k}={values[k]}\n' for k in sorted(required)) + 'CORE_WEB_PORT=80\n')
    args = [*flags, 'config', '--format', 'json']
    before = deploy(config, *args)
    assert before.returncode == 0
    assert deploy(config, 'sync-env').returncode == 0
    after = deploy(config, *args)
    assert after.returncode == 0
    assert json.loads(before.stdout) == json.loads(after.stdout)
    assert 'CORE_BOCHA_API_KEY=\n' in config.read_text()
    assert 'CORE_BOCHA_API_KEY' in deploy(config, 'check-env').stdout
    config.write_text(config.read_text().replace('CORE_BOCHA_API_KEY=', 'CORE_BOCHA_API_KEY=example_only'))
    services = json.loads(deploy(config, *args).stdout)['services']
    for service in ('api', 'worker'):
        assert services[service]['environment']['ZHIHENG_BOCHA_API_KEY'] == 'example_only'
