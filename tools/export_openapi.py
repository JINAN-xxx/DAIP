"""Export public API schema fixtures without starting application services."""

import argparse
import json
from pathlib import Path

from cryptography.fernet import Fernet
from pydantic import SecretStr

from daip.api.common.openapi import generate_schema
from daip.api.main import create_app
from daip.bootstrap.settings import Settings

SCHEMAS = {'resources-v1.json': '/api/v1/', 'inference-v1.json': '/v1/'}


def schema_documents() -> dict[str, object]:
    settings = Settings(
        database_url=SecretStr('postgresql+asyncpg://schema:unused@127.0.0.1:1/schema'),
        redis_url=SecretStr('redis://127.0.0.1:1/0'),
        credential_key=SecretStr(Fernet.generate_key().decode()),
    )
    app = create_app(settings)
    return {name: generate_schema(app, prefix) for name, prefix in SCHEMAS.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    documents = schema_documents()
    args.output.mkdir(parents=True, exist_ok=True)
    for name, document in documents.items():
        (args.output / name).write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n')
    print(f'Public API schema fixtures exported: {args.output}')


if __name__ == '__main__':
    main()
