"""Execute an immutable assistant skill package in a shared sandbox."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import PurePosixPath
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from daip.application.execution.sandbox_slots import reserve_sandbox_slot
from daip.application.files.objects import FileObjects
from daip.infrastructure.database import Database
from daip.infrastructure.sandbox import SandboxFactory, SandboxFile, SandboxInput, sandbox_path
from daip.modules.files.public import AttachmentSummary, FileService, PreparedAttachment
from daip.modules.skills.public import SkillSelection, SkillService
from daip.modules.work.public import WorkAgentStore
from daip.runtime.contracts import ClaimedRun
from daip.runtime.runs import RunStore
from daip.shared.errors import AppError
from daip.shared.principal import Principal
from daip.shared.text import storage_text

NODE = '/usr/local/bin/node'
SCRIPT_TYPES = {
    '.py': '/usr/local/bin/python',
    '.sh': '/bin/bash',
    '.js': NODE,
    '.mjs': NODE,
    '.cjs': NODE,
}
MAX_SCRIPT_ARGS = 32
MAX_SCRIPT_ARG_BYTES = 2048
MAX_SCRIPT_CALLS = 4
MAX_SCRIPT_OUTPUT = 6000
MAX_PREVIEW_STDERR = 1500

Stage = Callable[[str], Awaitable[None]]


class ScriptRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    skill: str = Field(min_length=1, max_length=160)
    script: str = Field(min_length=1, max_length=700)
    args: list[str] = Field(default_factory=list, max_length=MAX_SCRIPT_ARGS)

    @classmethod
    def parse(cls, arguments: str) -> 'ScriptRequest':
        try:
            request = cls.model_validate_json(arguments)
        except ValidationError as error:
            raise AppError('assistant_script_invalid', '技能脚本参数格式无效', 422) from error
        if any(len(arg.encode()) > MAX_SCRIPT_ARG_BYTES or '\x00' in arg for arg in request.args):
            raise AppError('assistant_script_invalid', '技能脚本参数过长或包含无效字符', 422)
        return request


def _launch_script(request: ScriptRequest) -> str:
    path = sandbox_path('inputs/skill/' + request.script, roots=('inputs',))
    if request.script.startswith('/') or not path.startswith('inputs/skill/'):
        raise AppError('assistant_script_invalid', '请选择技能包内的脚本', 422)
    interpreter = SCRIPT_TYPES.get(PurePosixPath(path).suffix.lower())
    if interpreter is None:
        raise AppError('assistant_script_invalid', '请选择技能包内的 Python、Shell 或 Node.js 脚本', 422)
    if interpreter == NODE:
        relative = path.removeprefix('inputs/skill/')
        # Some Node.js skills create caches relative to their own script directory.
        return (
            'import shutil, subprocess, tempfile\n'
            'from pathlib import Path\n'
            "with tempfile.TemporaryDirectory(dir='/workspace/working') as directory:\n"
            "    package = Path(directory) / 'skill'\n"
            "    shutil.copytree('/workspace/inputs/skill', package, copy_function=shutil.copyfile)\n"
            f'    entry = package / {relative!r}\n'
            f'    command = [{interpreter!r}, str(entry), *{request.args!r}]\n'
            '    raise SystemExit(subprocess.run(command, check=False).returncode)\n'
        )
    command = [interpreter, '/workspace/' + path, *request.args]
    return f'import subprocess\nraise SystemExit(subprocess.run({command!r}, check=False).returncode)\n'


class AssistantSkillScripts:
    def __init__(
        self,
        database: Database,
        runs: RunStore,
        slots: WorkAgentStore,
        sandbox: SandboxFactory,
        skills: SkillService,
        files: FileService,
        objects: FileObjects,
        *,
        limit: int,
        image: str,
        lifetime: int,
    ) -> None:
        self.database, self.runs, self.slots, self.sandbox = database, runs, slots, sandbox
        self.skills, self.files, self.objects = skills, files, objects
        self.limit, self.image, self.lifetime = limit, image, lifetime

    async def execute(
        self,
        claim: ClaimedRun,
        principal: Principal,
        skill_owner: UUID,
        selection: SkillSelection,
        attachments: list[AttachmentSummary],
        request: ScriptRequest,
        *,
        conversation_id: UUID | None,
        deadline: datetime,
        guard: Callable[[], Awaitable[None]],
        stage: Stage,
    ) -> tuple[str, list[AttachmentSummary]]:
        script = _launch_script(request)
        selected = next((skill for skill in selection.revisions if skill.slug == request.skill), None)
        if selected is None:
            raise AppError('skill_unavailable', '请使用本轮助手已绑定的技能', 422)
        async with self.database.sessions() as session:
            package = await self.skills.frozen_package(session, skill_owner, selected)
        if request.script not in {path for path, _ in package.files}:
            raise AppError('assistant_script_invalid', '指定的脚本不在当前技能版本中', 422)
        inputs = tuple(SandboxInput('inputs/skill/' + path, content) for path, content in package.files)
        lease = await reserve_sandbox_slot(
            self.database,
            self.runs,
            self.slots,
            claim,
            task_id=None,
            limit=self.limit,
            image=self.image,
            lifetime=self.lifetime,
            deadline=deadline,
            on_wait=lambda: stage('waiting_sandbox'),
        )
        sandbox = None
        attempted_create = False
        try:
            await guard()
            if conversation_id is not None:
                inputs += await self._inputs(conversation_id, principal, attachments)
            await stage('running')
            attempted_create = True
            sandbox = await self.sandbox.create(claim.id, claim.attempt_id, inputs=inputs)
            async with self.database.sessions.begin() as session:
                await self.slots.bind_sandbox(session, lease.id, claim.attempt_id, sandbox.id)
            # Provisioning may outlive the key or the caller's script grant.
            await guard()
            outcome = await sandbox.execute(script)
            if outcome.timed_out or outcome.exit_code:
                message = '技能脚本执行超时' if outcome.timed_out else '技能脚本执行失败'
                details: dict[str, object] | None = None
                if claim.resource_type == 'agent_preview':
                    details = {
                        'stderr': storage_text(outcome.stderr.strip())[-MAX_PREVIEW_STDERR:],
                        'output': storage_text(outcome.stdout)[:MAX_SCRIPT_OUTPUT],
                    }
                raise AppError(
                    'assistant_script_failed', f'{message}（退出码 {outcome.exit_code}）', 422, details=details
                )
            outputs = tuple(
                item for item in await sandbox.collect_outputs() if item.validation.get('valid') and item.content
            )
            await guard()
            artifacts = await self._publish(claim, conversation_id, principal, outputs) if outputs else []
            return storage_text(outcome.stdout)[:MAX_SCRIPT_OUTPUT], artifacts
        finally:
            if sandbox is not None:
                error = None
                try:
                    await sandbox.close()
                except Exception:
                    error = '执行环境回收尚未确认，后台将继续清理'
                async with self.database.sessions.begin() as session:
                    await self.slots.close_sandbox(
                        session,
                        lease.id,
                        claim.attempt_id,
                        status='cleanup_pending' if error else 'closed',
                        error=error,
                        sandbox_id=sandbox.id,
                    )
            elif not attempted_create:
                async with self.database.sessions.begin() as session:
                    await self.slots.close_sandbox(session, lease.id, claim.attempt_id)

    async def _inputs(
        self, conversation_id: UUID, principal: Principal, attachments: list[AttachmentSummary]
    ) -> tuple[SandboxInput, ...]:
        files = []
        for index, attachment in enumerate(attachments, start=1):
            async with self.database.sessions() as session:
                await self.files.references.require_scoped_attachment(
                    session, principal, attachment.file_id, resource_type='agent_chat', resource_id=conversation_id
                )
                ticket = await self.files.read_ticket(session, principal, attachment.file_id)
            content = await self.files.read_content(ticket)
            path = sandbox_path(f'inputs/attachments/{index}/{attachment.original_filename}')
            files.append(SandboxInput(path, content))
        return tuple(files)

    async def _publish(
        self, claim: ClaimedRun, conversation_id: UUID | None, principal: Principal, outputs: tuple[SandboxFile, ...]
    ) -> list[AttachmentSummary]:
        keys = []
        try:
            for item in outputs:
                storage_key = await self.files.storage.put(item.content)
                keys.append(storage_key)
        except BaseException:
            for key in keys:
                await self.objects.discard_unregistered(key)
            raise
        async with self.objects.registrations(tuple(keys)) as session:
            await self.runs.lock_execution(session, claim.id, claim.attempt_id, allow_cancel=False)
            attachments = []
            for item, key in zip(outputs, keys, strict=True):
                info = await self.files.create(
                    session,
                    principal,
                    filename=PurePosixPath(item.path).name,
                    content=item.content,
                    storage_key=key,
                    purpose='assistant_preview' if conversation_id is None else 'assistant_artifact',
                )
                summary = AttachmentSummary(
                    file_id=info.id,
                    original_filename=info.original_filename,
                    mime=info.mime,
                    size=info.size,
                    sha256=info.sha256,
                    owner_id=principal.id,
                )
                attachments.append(
                    PreparedAttachment(summary=summary, version=info.version, acl_version=info.acl_version)
                )
            # Preview files are scoped by the owning Run's output list and expire with no permanent reference.
            if conversation_id is not None:
                await self.files.references.attach(
                    session, principal, tuple(attachments), resource_type='agent_chat', resource_id=conversation_id
                )
            snapshot = await self.runs.projection(session, claim.id)
            details = snapshot.result or {}
            existing = details.get('output_files', [])
            if not isinstance(existing, list):
                raise AppError('assistant_script_result_invalid', '技能结果文件记录损坏', 409)
            if not await self.runs.project(
                session,
                claim.id,
                claim.attempt_id,
                snapshot.text,
                snapshot.reasoning,
                result={
                    **details,
                    'output_files': [*existing, *(item.summary.model_dump(mode='json') for item in attachments)],
                },
            ):
                raise AppError('execution_lost', '助手执行权已失效', 409)
        return [attachment.summary for attachment in attachments]
