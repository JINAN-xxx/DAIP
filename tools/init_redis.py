"""Provision a Redis password in an existing deployment configuration."""

import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

PASSWORD_LINE = re.compile(r'^\s*(?:export\s+)?CORE_REDIS_PASSWORD\s*=(.*)$')


def initialize(target: Path) -> bool:
    content = target.read_text()
    lines = content.splitlines()
    fields = [index for index, line in enumerate(lines) if PASSWORD_LINE.fullmatch(line)]
    if len(fields) > 1:
        raise ValueError('Duplicate CORE_REDIS_PASSWORD in the core configuration.')
    if fields:
        current = lines[fields[0]].split('=', 1)[1].split(' #', 1)[0].strip().strip('"\'')
        if current:
            if not re.fullmatch(r'[A-Za-z0-9_-]+', current):
                raise ValueError('CORE_REDIS_PASSWORD must be URL-safe.')
            return False

    setting = f'CORE_REDIS_PASSWORD={secrets.token_urlsafe(32)}'
    if fields:
        lines[fields[0]] = setting
    else:
        lines.append(setting)

    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=target.parent, prefix='.redis-env-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write('\n'.join(lines) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def main() -> int:
    try:
        changed = initialize(Path(sys.argv[1]).expanduser().resolve(strict=True))
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print('Initialized the Redis password.' if changed else 'Redis password is already configured.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
