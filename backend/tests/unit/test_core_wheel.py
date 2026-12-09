import runpy
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[3]
CHECKER_PATH = SOURCE_ROOT / 'tools/check_core_wheel.py'
BACKEND_ROOT = SOURCE_ROOT / 'backend'
MIGRATION_ROOT = BACKEND_ROOT / 'migrations'
DATABASE_MODULE = 'daip/infrastructure/database.py'
MIGRATION_PREFIX = 'daip_platform-0.1.0.data/data/share/daip/migrations/'
MIGRATION_FILES = {
    MIGRATION_PREFIX + path.relative_to(MIGRATION_ROOT).as_posix(): path
    for path in [MIGRATION_ROOT / 'env.py', *sorted((MIGRATION_ROOT / 'versions').glob('*.py'))]
}
DIST_INFO = 'daip_platform-0.1.0.dist-info'
METADATA_MEMBER = DIST_INFO + '/METADATA'
LICENSE_METADATA = (
    'Metadata-Version: 2.4\nName: daip-platform\nVersion: 0.1.0\n'
    'License-Expression: MIT\nLicense-File: LICENSE\nLicense-File: THIRD_PARTY_NOTICES.md\n'
)
REQUIRED_MEMBERS = (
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
    *MIGRATION_FILES,
)


@pytest.fixture
def verify_wheel() -> Callable[[Path], Path]:
    namespace = runpy.run_path(str(CHECKER_PATH))
    return cast('Callable[[Path], Path]', namespace['verify_core_wheel'])


def write_wheel(
    directory: Path,
    members: tuple[str, ...],
    *,
    contents: dict[str, str | bytes] | None = None,
    omit: tuple[str, ...] = (),
) -> Path:
    entries: dict[str, str | bytes] = dict.fromkeys(members, '')
    if DATABASE_MODULE in entries:
        entries[DATABASE_MODULE] = (BACKEND_ROOT / 'src' / DATABASE_MODULE).read_bytes()
    for member in set(members) & MIGRATION_FILES.keys():
        entries[member] = MIGRATION_FILES[member].read_bytes()
    entries[METADATA_MEMBER] = LICENSE_METADATA
    for filename in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        entries[f'{DIST_INFO}/licenses/{filename}'] = (SOURCE_ROOT / filename).read_bytes()
    entries.update(contents or {})
    path = directory / 'daip_platform-0.1.0-py3-none-any.whl'
    with zipfile.ZipFile(path, 'w') as archive:
        for member, content in entries.items():
            if member not in omit:
                archive.writestr(member, content)
    return path


def test_accepts_core_and_builtin_cli(verify_wheel: Callable[[Path], Path], tmp_path: Path) -> None:
    wheel = write_wheel(tmp_path, REQUIRED_MEMBERS)

    assert verify_wheel(tmp_path) == wheel


@pytest.mark.parametrize(
    'forbidden',
    [
        '.env',
        'daip/.env.production',
        'config/env.py',
        'plugins/ai/hooks.py',
        'legacy/backend/app.py',
        'cli/main.py',
        'daip/modules/models/adapters/chat_agent.py',
        'daip/modules/agents/context.py',
        'daip/modules/agents/history.py',
        'daip/modules/chat/summary_policy.py',
        'daip/modules/chat/adapters/agent.py',
        'daip/modules/chat/adapters/checkpoints.py',
    ],
)
def test_rejects_environment_or_legacy_files(
    verify_wheel: Callable[[Path], Path], tmp_path: Path, forbidden: str
) -> None:
    write_wheel(tmp_path, (*REQUIRED_MEMBERS, forbidden))

    with pytest.raises(ValueError, match='legacy runtime or environment'):
        verify_wheel(tmp_path)


def test_rejects_a_wheel_missing_the_cli(verify_wheel: Callable[[Path], Path], tmp_path: Path) -> None:
    write_wheel(tmp_path, ('daip/__init__.py', 'daip/py.typed'))

    with pytest.raises(ValueError, match=r'daip/cli/main\.py'):
        verify_wheel(tmp_path)


@pytest.mark.parametrize('member', MIGRATION_FILES)
def test_requires_all_database_migration_revisions(
    verify_wheel: Callable[[Path], Path], tmp_path: Path, member: str
) -> None:
    write_wheel(
        tmp_path,
        REQUIRED_MEMBERS,
        omit=(member,),
    )
    with pytest.raises(ValueError, match='migration'):
        verify_wheel(tmp_path)


def test_rejects_stale_or_extra_migration_resources(verify_wheel: Callable[[Path], Path], tmp_path: Path) -> None:
    write_wheel(tmp_path, REQUIRED_MEMBERS, contents={MIGRATION_PREFIX + 'env.py': '# stale migration environment'})
    with pytest.raises(ValueError, match='migration content differs'):
        verify_wheel(tmp_path)

    extra = MIGRATION_PREFIX + 'versions/deleted_migration.py'
    write_wheel(tmp_path, (*REQUIRED_MEMBERS, extra))
    with pytest.raises(ValueError, match='migration inventory differs'):
        verify_wheel(tmp_path)


def test_rejects_wheel_with_mismatched_runtime_schema_version(
    verify_wheel: Callable[[Path], Path], tmp_path: Path
) -> None:
    write_wheel(tmp_path, REQUIRED_MEMBERS, contents={DATABASE_MODULE: "SCHEMA_REVISION = 'wrong'"})
    with pytest.raises(ValueError, match='Alembic and runtime schema revisions differ'):
        verify_wheel(tmp_path)


@pytest.mark.parametrize('member', ['daip/modules/billing/public.py', 'daip/api/console/billing.py'])
def test_requires_platform_billing_resources(verify_wheel: Callable[[Path], Path], tmp_path: Path, member: str) -> None:
    write_wheel(tmp_path, tuple(name for name in REQUIRED_MEMBERS if name != member))
    with pytest.raises(ValueError, match='missing'):
        verify_wheel(tmp_path)


@pytest.mark.parametrize('member', ['daip/shared/references.py', 'daip/application/developer/management.py'])
def test_requires_resource_lifecycle_services(
    verify_wheel: Callable[[Path], Path], tmp_path: Path, member: str
) -> None:
    write_wheel(tmp_path, tuple(name for name in REQUIRED_MEMBERS if name != member))
    with pytest.raises(ValueError, match='missing'):
        verify_wheel(tmp_path)


@pytest.mark.parametrize(
    'member',
    [
        'daip/application/work/tools.py',
        'daip/infrastructure/agents/adapters/workspace.py',
        'daip/infrastructure/sandbox/adapters/opensandbox.py',
        'daip/modules/files/adapters/workspace_worker.py',
    ],
)
def test_requires_workspace_execution_resources(
    verify_wheel: Callable[[Path], Path],
    tmp_path: Path,
    member: str,
) -> None:
    write_wheel(tmp_path, tuple(name for name in REQUIRED_MEMBERS if name != member))
    with pytest.raises(ValueError, match='missing'):
        verify_wheel(tmp_path)


@pytest.mark.parametrize('filename', ['LICENSE', 'THIRD_PARTY_NOTICES.md'])
@pytest.mark.parametrize('changed', [False, True])
def test_rejects_missing_or_changed_project_license(
    verify_wheel: Callable[[Path], Path], tmp_path: Path, filename: str, changed: bool
) -> None:
    member = f'{DIST_INFO}/licenses/{filename}'
    write_wheel(
        tmp_path,
        REQUIRED_MEMBERS,
        contents={member: b'replaced license'} if changed else None,
        omit=() if changed else (member,),
    )
    with pytest.raises(ValueError, match='license content'):
        verify_wheel(tmp_path)


@pytest.mark.parametrize(
    'metadata',
    [
        LICENSE_METADATA.replace('License-Expression: MIT', 'License-Expression: Apache-2.0'),
        LICENSE_METADATA.replace('License-File: THIRD_PARTY_NOTICES.md\n', ''),
        LICENSE_METADATA + 'License-File: UNDECLARED_NOTICE\n',
    ],
)
def test_rejects_incorrect_license_metadata(
    verify_wheel: Callable[[Path], Path], tmp_path: Path, metadata: str
) -> None:
    write_wheel(tmp_path, REQUIRED_MEMBERS, contents={METADATA_MEMBER: metadata})
    with pytest.raises(ValueError, match='METADATA'):
        verify_wheel(tmp_path)


def test_requires_project_metadata(verify_wheel: Callable[[Path], Path], tmp_path: Path) -> None:
    write_wheel(tmp_path, REQUIRED_MEMBERS, omit=(METADATA_MEMBER,))
    with pytest.raises(ValueError, match='METADATA'):
        verify_wheel(tmp_path)


@pytest.mark.parametrize('filename', ['LICENSE', 'THIRD_PARTY_NOTICES.md'])
def test_rejects_backend_license_copy_drift(tmp_path: Path, filename: str) -> None:
    namespace = runpy.run_path(str(CHECKER_PATH))
    read_licenses = cast('Callable[[Path], dict[str, bytes]]', namespace['source_license_files'])
    (tmp_path / 'backend').mkdir()
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        (tmp_path / name).write_bytes((SOURCE_ROOT / name).read_bytes())
        (tmp_path / 'backend' / name).write_bytes((SOURCE_ROOT / name).read_bytes())
    (tmp_path / 'backend' / filename).write_bytes(b'changed copyright')
    with pytest.raises(ValueError, match='copy differs'):
        read_licenses(tmp_path)


def fixture_source_package(directory: Path) -> None:
    for member in REQUIRED_MEMBERS:
        if member.startswith('daip/') and member.endswith('.py'):
            path = directory / member
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((BACKEND_ROOT / 'src' / member).read_bytes() if member == DATABASE_MODULE else b'')
    shutil.copytree(MIGRATION_ROOT, directory.parent / 'migrations', ignore=shutil.ignore_patterns('__pycache__'))


def test_accepts_wheel_with_exact_source_files_and_contents(tmp_path: Path) -> None:
    source = tmp_path / 'src'
    fixture_source_package(source)
    wheel = write_wheel(tmp_path, REQUIRED_MEMBERS)
    verifier = cast('Callable[..., Path]', runpy.run_path(str(CHECKER_PATH))['verify_core_wheel'])
    assert verifier(tmp_path, source_root=source) == wheel


def test_rejects_diverged_alembic_migration_graph(tmp_path: Path) -> None:
    source = tmp_path / 'src'
    fixture_source_package(source)
    (tmp_path / 'migrations/versions/orphan.py').write_text(
        "revision = 'orphan'\ndown_revision = None\nbranch_labels = None\ndepends_on = None\n"
    )
    write_wheel(tmp_path, REQUIRED_MEMBERS)
    verifier = cast('Callable[..., Path]', runpy.run_path(str(CHECKER_PATH))['verify_core_wheel'])
    with pytest.raises(ValueError, match='Expected one Alembic migration head'):
        verifier(tmp_path, source_root=source)


def test_rejects_source_with_mismatched_runtime_schema_version(tmp_path: Path) -> None:
    source = tmp_path / 'src'
    fixture_source_package(source)
    (source / DATABASE_MODULE).write_text("SCHEMA_REVISION = 'wrong'")
    write_wheel(tmp_path, REQUIRED_MEMBERS)
    verifier = cast('Callable[..., Path]', runpy.run_path(str(CHECKER_PATH))['verify_core_wheel'])
    with pytest.raises(ValueError, match='Alembic and runtime schema revisions differ'):
        verifier(tmp_path, source_root=source)


def test_rejects_deleted_module_left_in_build_cache(tmp_path: Path) -> None:
    source = tmp_path / 'src'
    fixture_source_package(source)
    write_wheel(tmp_path, (*REQUIRED_MEMBERS, 'daip/obsolete_cached_module.py'))
    verifier = cast('Callable[..., Path]', runpy.run_path(str(CHECKER_PATH))['verify_core_wheel'])
    with pytest.raises(ValueError, match='unexpected'):
        verifier(tmp_path, source_root=source)


def test_rejects_missing_new_source_file_in_wheel(tmp_path: Path) -> None:
    source = tmp_path / 'src'
    fixture_source_package(source)
    (source / 'daip/new_module.py').write_text('# new source')
    write_wheel(tmp_path, REQUIRED_MEMBERS)
    verifier = cast('Callable[..., Path]', runpy.run_path(str(CHECKER_PATH))['verify_core_wheel'])
    with pytest.raises(ValueError, match='missing'):
        verifier(tmp_path, source_root=source)


def test_rejects_stale_contents_under_an_existing_module_name(tmp_path: Path) -> None:
    source = tmp_path / 'src'
    fixture_source_package(source)
    (source / 'daip/cli/main.py').write_text('# updated source')
    write_wheel(tmp_path, REQUIRED_MEMBERS)
    verifier = cast('Callable[..., Path]', runpy.run_path(str(CHECKER_PATH))['verify_core_wheel'])
    with pytest.raises(ValueError, match='content differs'):
        verifier(tmp_path, source_root=source)
