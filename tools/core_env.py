"""Create and extend private DAIP instance settings from the tracked Compose template."""

import base64
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / 'deploy/core/.env.core.example'
ASSIGNMENT = re.compile(r'^\s*(?:export\s+)?(CORE_[A-Z0-9_]+)\s*[:=](.*)$')
SECRET_BYTES = {
    'CORE_DB_PASSWORD': 32,
    'CORE_REDIS_PASSWORD': 32,
    'CORE_VECTOR_ACCESS_KEY': 24,
    'CORE_VECTOR_SECRET_KEY': 36,
    'CORE_FILES_ROOT_USER': 24,
    'CORE_FILES_ROOT_PASSWORD': 36,
    'CORE_FILES_ACCESS_KEY': 24,
    'CORE_FILES_SECRET_KEY': 36,
    'CORE_SANDBOX_API_KEY': 36,
}
# Existing deployments may use implicit legacy names, local-only binding or custom images.
INSTANCE_SETTINGS = {
    'CORE_COMPOSE_PROJECT',
    'CORE_DB_NAME',
    'CORE_DB_USER',
    'CORE_FILES_BUCKET',
    'CORE_WORKER_QUEUE',
    'CORE_WEB_BIND',
    'CORE_BACKEND_IMAGE',
    'CORE_FRONTEND_IMAGE',
    'CORE_SANDBOX_RUNTIME_IMAGE',
    'CORE_SANDBOX_MANAGER_IMAGE',
}
GENERATED = {*SECRET_BYTES, 'CORE_CREDENTIAL_KEY'}


def settings(content: str) -> dict[str, str]:
    result = {}
    for line in content.lstrip('\ufeff').splitlines():
        match = ASSIGNMENT.fullmatch(line)
        if match:
            name, value = match.groups()
            if name in result:
                raise ValueError(f'配置项 {name} 重复，请先确认应保留的设置。')
            result[name] = value.strip()
    return result


def initialize(target: Path, template: str) -> None:
    overrides = {
        **{name: secrets.token_urlsafe(size) for name, size in SECRET_BYTES.items()},
        'CORE_CREDENTIAL_KEY': base64.urlsafe_b64encode(os.urandom(32)).decode(),
        'CORE_COOKIE_SECURE': 'false',
        'CORE_ALLOWED_ORIGINS': '["http://127.0.0.1:19080"]',
        'CORE_SANDBOX_URL': 'http://host.docker.internal:19192',
    }
    lines = []
    for line in template.splitlines():
        name = line.partition('=')[0]
        lines.append(f'{name}={overrides.pop(name)}' if name in overrides else line)
    if overrides:
        raise ValueError('配置模板缺少初始化字段：' + ', '.join(sorted(overrides)))
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
        stream.write('\n'.join(lines) + '\n')
    print(f'已创建配置文件 {target}，工作空间联网搜索需另填 CORE_BOCHA_API_KEY。')


def append_defaults(target: Path, before: bytes, additions: dict[str, str]) -> None:
    newline = '\r\n' if b'\r\n' in before else '\n'
    suffix = newline.join(f'{key}={value}' for key, value in additions.items())
    original = target.stat()
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.env.sync-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(before)
            stream.write(f'{newline}# DAIP optional settings{newline}{suffix}{newline}'.encode())
            stream.flush()
            os.fsync(stream.fileno())
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), original.st_uid, original.st_gid)
            if target.read_bytes() != before:
                raise ValueError('配置文件已被其他进程修改，请重新检查。')
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def has_value(value: str) -> bool:
    raw = value.partition(' #')[0].strip().strip('"\'').strip()
    return bool(raw) and not raw.startswith('#') and raw != '[]'


def inspect_settings(target: Path, template: str, *, sync: bool) -> None:
    before = target.read_bytes()
    current = settings(before.decode('utf-8'))
    defaults = settings(template)
    missing = {key: value for key, value in defaults.items() if key not in current}
    manual_keys = GENERATED | INSTANCE_SETTINGS
    additions = {key: value for key, value in missing.items() if key not in manual_keys}
    if sync and additions:
        append_defaults(target, before, additions)
    action = '已补充' if sync else '可补充'
    print(f'{action} {len(additions)} 项')
    for name in additions:
        print(f'  {name}')
    manual = missing.keys() & manual_keys
    if manual:
        print('需按原实例核对的缺项', ', '.join(sorted(manual)))
    for key in sorted(GENERATED & current.keys()):
        if not has_value(current[key]):
            print(f'{key} 为空，请核对当前实例使用的凭据。')
    for key, feature in (
        ('CORE_BOCHA_API_KEY', '工作空间联网搜索'),
        ('CORE_MCP_ALLOWED_ENDPOINTS', '外部 MCP 工具接入'),
        ('CORE_GRAPH_DATABASE_URL', '知识图谱独立数据库'),
    ):
        if not has_value(current.get(key, '')):
            print(f'{feature}未配置，请按需填写 {key}')


def main() -> int:
    command, path = sys.argv[1:]
    try:
        target = Path(path).expanduser().resolve()
        template = TEMPLATE.read_text(encoding='utf-8')
        if command == 'init':
            initialize(target, template)
        else:
            inspect_settings(target, template, sync=command == 'sync-env')
    except FileExistsError:
        print('配置文件已存在，请使用 check-env 或 sync-env。', file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
