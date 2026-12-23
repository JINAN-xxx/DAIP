"""Validate each deployment role through Docker Compose without starting services."""

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[3]
SECRET_FIELDS = (
    'CORE_DB_PASSWORD',
    'CORE_REDIS_PASSWORD',
    'CORE_CREDENTIAL_KEY',
    'CORE_FILES_ROOT_USER',
    'CORE_FILES_ROOT_PASSWORD',
    'CORE_FILES_ACCESS_KEY',
    'CORE_FILES_SECRET_KEY',
    'CORE_VECTOR_ACCESS_KEY',
    'CORE_VECTOR_SECRET_KEY',
    'CORE_SANDBOX_API_KEY',
)


@pytest.fixture
def compose_environment() -> dict[str, str]:
    try:
        subprocess.run(['docker', 'compose', 'version'], capture_output=True, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pytest.skip('Docker Compose v2 is required to render deployment configuration')
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith(('CORE_', 'COMPOSE_'))
    }
    environment.update(dict.fromkeys(SECRET_FIELDS, 'example-only'))
    environment['COMPOSE_PROFILES'] = 'workspace'
    return environment


def render(command: list[str], environment: dict[str, str]) -> dict:
    result = subprocess.run(
        command + ['config', '--format', 'json'],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize('acr', [False, True])
def test_single_host_keeps_local_services_and_dependencies(compose_environment: dict[str, str], acr: bool) -> None:
    command = ['bash', 'deploy.sh', '--env-file', 'deploy/core/.env.core.example']
    if acr:
        command.append('--acr')
    config = render(command, compose_environment)
    services = config['services']
    assert set(services) == {
        'api', 'web', 'worker', 'migrator', 'postgres', 'redis', 'file-objects', 'file-objects-init',
        'milvus', 'vector-etcd', 'vector-objects', 'sandbox-manager', 'sandbox-runtime',
    }
    for name in ('api', 'worker', 'migrator'):
        assert urlsplit(services[name]['environment']['ZHIHENG_DATABASE_URL']).hostname == 'postgres'
        assert urlsplit(services[name]['environment']['ZHIHENG_REDIS_URL']).hostname == 'redis'
    assert 'migrator' in services['worker']['depends_on']
    assert 'worker' in services['api']['depends_on']
    assert all(not services[name].get('ports') for name in ('postgres', 'redis', 'milvus'))
    assert len(services['file-objects']['ports']) == 1
    if acr:
        assert services['postgres']['image'].startswith('registry.cn-hangzhou.aliyuncs.com/')


@pytest.mark.parametrize(
    ('role', 'expected'),
    [
        ('app', {'api', 'web'}),
        ('worker', {'worker', 'sandbox-manager', 'sandbox-runtime', 'sandbox-status'}),
        ('migration', {'migrator'}),
        ('data', {'postgres', 'redis', 'file-objects', 'file-objects-init', 'milvus', 'vector-etcd', 'vector-objects'}),
    ],
)
def test_distributed_roles_are_independent(
    compose_environment: dict[str, str], role: str, expected: set[str]
) -> None:
    config = render(
        ['bash', 'deploy-distributed.sh', '--env-file', 'deploy/distributed/.env.node.example', role],
        compose_environment,
    )
    services = config['services']
    assert set(services) == expected
    for name in ('api', 'worker', 'migrator'):
        if name not in services:
            continue
        env = services[name]['environment']
        for key in ('ZHIHENG_DATABASE_URL', 'ZHIHENG_REDIS_URL', 'ZHIHENG_FILES_S3_ENDPOINT', 'ZHIHENG_MILVUS_URI'):
            assert urlsplit(env[key]).hostname == '10.20.0.10'
        assert not services[name].get('depends_on')
    if role == 'app':
        assert services['api']['environment']['ZHIHENG_SANDBOX_URL'] == 'http://10.20.0.11:19193'
        assert not services['api'].get('ports')
        assert 'daip.example.com:443' in config['configs']['web-host-policy']['content']
        assert 'set_real_ip_from 10.20.0.14;' in config['configs']['ingress-real-ip']['content']
    if role == 'worker':
        assert services['worker']['environment']['ZHIHENG_SANDBOX_URL'] == 'http://host.docker.internal:19192'
        assert services['sandbox-manager']['environment']['ZHIHENG_SANDBOX_BLOCKED_NETWORKS'] == '10.20.0.10,10.20.0.11'
        proxy = config['configs']['sandbox-status-proxy']['content']
        assert 'location = /health' in proxy and 'location = /platform/profile' in proxy
        assert 'location / { return 404; }' in proxy
    if role == 'data':
        for name in ('postgres', 'redis', 'file-objects', 'milvus'):
            assert any(port['host_ip'] == '10.20.0.10' for port in services[name]['ports'])
        for name in ('vector-etcd', 'vector-objects'):
            assert not services[name].get('ports')


def test_data_start_waits_for_services_then_runs_initializer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = tmp_path / 'commands.jsonl'
    docker = tmp_path / 'docker'
    docker.write_text(
        '#!/usr/bin/env python3\n'
        'import json, os, sys\n'
        'with open(os.environ["TEST_DOCKER_CALLS"], "a") as output:\n'
        '    output.write(json.dumps(sys.argv[1:]) + "\\n")\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('TEST_DOCKER_CALLS', str(commands))
    subprocess.run(
        [
            'bash', 'deploy-distributed.sh', '--env-file', 'deploy/distributed/.env.node.example',
            'data', 'up', '--wait-timeout', '120',
        ],
        cwd=ROOT,
        check=True,
    )
    start, init = [json.loads(line) for line in commands.read_text().splitlines()]
    assert start[-4:] == ['postgres', 'redis', 'file-objects', 'milvus']
    assert '--wait' in start and '--no-build' in start
    assert init[-6:] == ['run', '--rm', '--no-deps', '--interactive=false', '-T', 'file-objects-init']
