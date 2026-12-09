"""Verify runtime files, source inventory, migrations and licenses in a platform wheel."""

import argparse
import ast
import zipfile
from email.parser import BytesParser
from pathlib import Path

from alembic.script import ScriptDirectory

DATABASE_MODULE = 'daip/infrastructure/database.py'
DEFAULT_SOURCE_ROOT = Path(__file__).resolve().parents[1] / 'backend' / 'src'

REQUIRED_FILES = frozenset(
    {
        'daip/cli/main.py',
        'daip/__init__.py',
        'daip/py.typed',
        DATABASE_MODULE,
        'daip/shared/references.py',
        'daip/application/developer/management.py',
        'daip/modules/billing/public.py',
        'daip/modules/billing/contracts.py',
        'daip/modules/billing/orm.py',
        'daip/modules/billing/service.py',
        'daip/modules/billing/queries.py',
        'daip/modules/billing/projections.py',
        'daip/modules/billing/rates.py',
        'daip/modules/billing/commands.py',
        'daip/modules/billing/pricing.py',
        'daip/modules/billing/usage.py',
        'daip/modules/billing/ports.py',
        'daip/modules/billing/gate.py',
        'daip/application/billing/management.py',
        'daip/api/console/billing.py',
        'daip/api/main.py',
        'daip/api/common/openapi.py',
        'daip/api/common/examples.py',
        'daip/api/console/router.py',
        'daip/api/resources/router.py',
        'daip/api/inference/router.py',
        'daip/api/inference/schemas.py',
        'daip/api/inference/streaming.py',
        'daip/api/resources/schemas/files.py',
        'daip/api/resources/schemas/knowledge.py',
        'daip/api/resources/schemas/skills.py',
        'daip/api/resources/schemas/operations.py',
        'daip/application/developer/resources.py',
        'daip/application/identity/__init__.py',
        'daip/application/identity/accounts.py',
        'daip/modules/skills/public.py',
        'daip/modules/skills/package.py',
        'daip/modules/skills/validation.py',
        'daip/api/console/skills.py',
        'daip/modules/agents/public.py',
        'daip/modules/agents/LICENSE',
        'daip/application/agents/runs.py',
        'daip/application/agents/execution.py',
        'daip/modules/agents/execution.py',
        'daip/shared/agent.py',
        'daip/modules/models/summary.py',
        'daip/modules/work/history.py',
        'daip/api/console/agents.py',
        'daip/api/inference/agents.py',
        'daip/modules/work/public.py',
        'daip/application/work/runs.py',
        'daip/application/work/agent.py',
        'daip/application/work/context.py',
        'daip/application/work/execution.py',
        'daip/application/work/snapshots.py',
        'daip/application/work/tools.py',
        'daip/modules/work/agent.py',
        'daip/modules/work/agent_contracts.py',
        'daip/modules/work/agent_ports.py',
        'daip/infrastructure/agents/adapters/workspace.py',
        'daip/infrastructure/sandbox/__init__.py',
        'daip/infrastructure/sandbox/contracts.py',
        'daip/infrastructure/sandbox/paths.py',
        'daip/infrastructure/sandbox/adapters/opensandbox.py',
        'daip/bootstrap/sandbox.py',
        'daip/application/files/objects.py',
        'daip/modules/files/workspace_contracts.py',
        'daip/modules/files/adapters/workspace.py',
        'daip/modules/files/adapters/workspace_worker.py',
        'daip/application/chat/agent.py',
        'daip/application/models/trials.py',
        'daip/modules/models/capacity.py',
        'daip/modules/models/connections.py',
        'daip/modules/models/catalog.py',
        'daip/modules/models/bindings.py',
        'daip/modules/models/configuration.py',
        'daip/modules/models/rates.py',
        'daip/modules/models/projections.py',
        'daip/bootstrap/preflight.py',
        'daip/modules/files/parsing.py',
        'daip/modules/files/parsing_contracts.py',
        'daip/modules/files/parsing_orm.py',
        'daip/modules/files/adapters/native.py',
        'daip/modules/files/adapters/mineru.py',
        'daip/modules/files/adapters/mineru_cloud.py',
        'daip/infrastructure/agents/adapters/agent.py',
        'daip/modules/chat/execution.py',
        'daip/infrastructure/agents/adapters/checkpoints.py',
        'daip/application/execution/__init__.py',
        'daip/application/execution/admission.py',
        'daip/application/execution/authorization.py',
        'daip/application/execution/executor.py',
        'daip/application/execution/lifecycle.py',
        'daip/application/execution/recovery.py',
        'daip/api/console/work.py',
        'daip/api/console/files.py',
        'daip/modules/files/public.py',
        'daip/modules/files/jobs.py',
        'daip/modules/files/service.py',
        'daip/modules/files/queries.py',
        'daip/modules/files/lifecycle.py',
        'daip/modules/files/references.py',
        'daip/modules/files/metadata.py',
        'daip/infrastructure/file_storage.py',
        'daip/bootstrap/file_storage.py',
        'daip/cli/files.py',
        'daip/cli/legacy_files.py',
        'daip/modules/files/storage_migration.py',
        'daip/modules/files/adapters/native_worker.py',
        'daip/modules/knowledge/adapters/milvus.py',
        'daip/modules/knowledge/adapters/milvus_rpc.py',
        'daip/modules/knowledge/build.py',
        'daip/modules/knowledge/service.py',
        'daip/modules/knowledge/materials.py',
        'daip/modules/knowledge/build_admission.py',
        'daip/modules/knowledge/migration.py',
        'daip/modules/knowledge/references.py',
        'daip/modules/knowledge/values.py',
        'daip/modules/knowledge/retrieval.py',
        'daip/modules/knowledge/generations.py',
        'daip/application/knowledge/preparation.py',
        'daip/application/knowledge/jobs.py',
        'daip/api/console/knowledge.py',
        'daip/api/console/knowledge_graph.py',
        'daip/application/knowledge/graph/jobs.py',
        'daip/application/knowledge/graph/runs.py',
        'daip/modules/knowledge/adapters/lightrag/LICENSE',
        'daip/modules/knowledge/adapters/lightrag/tokenizer.py',
        'daip/modules/knowledge/adapters/lightrag/TIKTOKEN_LICENSE',
        'daip/modules/knowledge/adapters/lightrag/tokenizer_spec.json',
        'daip/modules/knowledge/adapters/lightrag/o200k_base.tiktoken',
        'daip/modules/knowledge/adapters/lightrag/__init__.py',
        'daip/modules/knowledge/adapters/lightrag/policy.py',
        'daip/modules/knowledge/adapters/lightrag/catalog.json',
        'daip/modules/knowledge/adapters/lightrag/factory.py',
        'daip/modules/knowledge/adapters/lightrag/gc.py',
        'daip/modules/knowledge/adapters/lightrag/managed.py',
        'daip/modules/knowledge/adapters/lightrag/owned_loop.py',
        'daip/modules/knowledge/adapters/lightrag/postgres.py',
        'daip/modules/knowledge/adapters/lightrag/registry.py',
        'daip/modules/knowledge/adapters/lightrag/results.py',
        'daip/modules/knowledge/adapters/lightrag/schema.py',
        'daip/modules/knowledge/adapters/lightrag/sdk.py',
        'daip/modules/knowledge/adapters/lightrag/sdk_hashes.json',
        'daip/modules/knowledge/adapters/lightrag/storage.py',
        'daip/modules/knowledge/adapters/lightrag/transport.py',
        'daip/modules/knowledge/adapters/lightrag/vector.py',
        'daip/modules/knowledge/graph/contracts.py',
        'daip/modules/knowledge/graph/lifecycle.py',
        'daip/modules/knowledge/graph/orm.py',
        'daip/modules/knowledge/graph/service.py',
        'daip/modules/knowledge/graph/store.py',
        'daip/worker/graph_runner.py',
    }
)


LICENSE_FILES = ('LICENSE', 'THIRD_PARTY_NOTICES.md')


def source_license_files(root: Path) -> dict[str, bytes]:
    contents = {}
    for filename in LICENSE_FILES:
        try:
            content = (root / filename).read_bytes()
            backend_content = (root / 'backend' / filename).read_bytes()
        except OSError as error:
            raise ValueError(f'Required source license file is unavailable: {filename}') from error
        if backend_content != content:
            raise ValueError(f'Backend license copy differs from the project root: {filename}')
        contents[filename] = content
    return contents


def verify_wheel_licenses(archive: zipfile.ZipFile, names: set[str]) -> str:
    metadata_files = [name for name in names if name.endswith('.dist-info/METADATA')]
    if len(metadata_files) != 1:
        raise ValueError('Core wheel must contain one project METADATA file')
    metadata_name = metadata_files[0]
    metadata = BytesParser().parsebytes(archive.read(metadata_name))
    if metadata.get('License-Expression') != 'MIT':
        raise ValueError('Core wheel METADATA must declare License-Expression: MIT')
    if set(metadata.get_all('License-File', [])) != set(LICENSE_FILES):
        raise ValueError('Core wheel METADATA must declare the project license and third-party notices')
    prefix = metadata_name.rsplit('/', 1)[0] + '/licenses/'
    for filename, content in source_license_files(Path(__file__).resolve().parents[1]).items():
        member = prefix + filename
        if member not in names or archive.read(member) != content:
            raise ValueError(f'Core wheel license content is missing or differs from the project root: {filename}')
    return metadata_name.removesuffix('.dist-info/METADATA')


def verify_source_inventory(archive: zipfile.ZipFile, source_root: Path) -> None:
    """A deleted source must not survive through setuptools' reused build/lib cache."""
    package = source_root / 'daip'
    if not package.is_dir():
        raise ValueError(f'Python source package is unavailable: {package}')
    expected = {path.relative_to(source_root).as_posix(): path for path in package.rglob('*.py')}
    actual = {name for name in archive.namelist() if name.startswith('daip/') and name.endswith('.py')}
    if actual != set(expected):
        raise ValueError(
            'Wheel Python source inventory differs: '
            f'unexpected={sorted(actual - set(expected))}, missing={sorted(set(expected) - actual)}'
        )
    changed = [name for name, path in expected.items() if archive.read(name) != path.read_bytes()]
    if changed:
        raise ValueError(f'Wheel Python source content differs: {sorted(changed)}')


def schema_revision(source: bytes) -> str:
    """Read the runtime's expected revision without importing runtime code."""
    values = [
        statement.value
        for statement in ast.parse(source).body
        if isinstance(statement, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == 'SCHEMA_REVISION' for target in statement.targets)
    ]
    if (
        len(values) != 1
        or not isinstance(values[0], ast.Constant)
        or not isinstance(values[0].value, str)
        or not values[0].value
    ):
        raise ValueError('Runtime SCHEMA_REVISION must be one nonempty string literal')
    return values[0].value


def verify_migration_inventory(archive: zipfile.ZipFile, source_root: Path, distribution: str) -> None:
    directory = source_root.parent / 'migrations'
    env_file = directory / 'env.py'
    scripts = sorted((directory / 'versions').glob('*.py'))
    if not env_file.is_file() or not scripts:
        raise ValueError(f'Migration source files are unavailable: {directory}')
    heads = ScriptDirectory(str(directory)).get_heads()
    if len(heads) != 1:
        raise ValueError(f'Expected one Alembic migration head, found {heads}')
    source_revision = schema_revision((source_root / DATABASE_MODULE).read_bytes())
    wheel_revision = schema_revision(archive.read(DATABASE_MODULE))
    if source_revision != heads[0] or wheel_revision != heads[0]:
        raise ValueError(
            'Alembic and runtime schema revisions differ: '
            f'head={heads[0]}, source={source_revision}, wheel={wheel_revision}'
        )

    prefix = f'{distribution}.data/data/share/daip/migrations/'
    expected = {prefix + path.relative_to(directory).as_posix(): path for path in [env_file, *scripts]}
    members = [name for name in archive.namelist() if name.startswith(prefix) and not name.endswith('/')]
    actual = set(members)
    if len(actual) != len(members):
        raise ValueError('Core wheel contains duplicate migration resources')
    if actual != set(expected):
        raise ValueError(
            'Wheel migration inventory differs: '
            f'unexpected={sorted(actual - set(expected))}, missing={sorted(set(expected) - actual)}'
        )
    changed = [name for name, path in expected.items() if archive.read(name) != path.read_bytes()]
    if changed:
        raise ValueError(f'Wheel migration content differs: {changed}')


def verify_core_wheel(directory: Path, *, source_root: Path | None = None) -> Path:
    wheels = sorted(directory.glob('daip_platform-*.whl'))
    if len(wheels) != 1:
        raise ValueError(f'Expected one platform wheel in {directory}, found {len(wheels)}')
    wheel = wheels[0]
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        missing = REQUIRED_FILES - names
        if missing:
            raise ValueError(f'Core wheel is missing: {", ".join(sorted(missing))}')
        distribution = verify_wheel_licenses(archive, names)
        verify_migration_inventory(archive, source_root or DEFAULT_SOURCE_ROOT, distribution)
        if source_root is not None:
            verify_source_inventory(archive, source_root)
    if any(
        name
        in {
            'daip/modules/models/adapters/chat_agent.py',
            'daip/modules/agents/history.py',
            'daip/modules/chat/summary_policy.py',
            'daip/modules/chat/adapters/agent.py',
            'daip/modules/chat/adapters/checkpoints.py',
            'daip/modules/agents/context.py',
            'daip/modules/knowledge/adapters/native.py',
            'daip/modules/knowledge/adapters/native_worker.py',
            'daip/modules/knowledge/adapters/mineru.py',
            'daip/modules/knowledge/adapters/mineru_cloud.py',
        }
        or name.startswith(('plugins/', 'config/', 'legacy/', 'cli/'))
        or any(part.startswith('.env') for part in Path(name).parts)
        for name in names
    ):
        raise ValueError('Core wheel includes legacy runtime or environment files')
    return wheel


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument(
        '--source-root',
        type=Path,
        help='Compare every packaged Python file with this src directory',
    )
    args = parser.parse_args()
    print(f'Core wheel verified: {verify_core_wheel(args.directory, source_root=args.source_root)}')


if __name__ == '__main__':
    main()
