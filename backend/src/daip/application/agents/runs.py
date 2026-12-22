import hashlib
import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from daip.application.agents.management import AgentManagementService, owner
from daip.application.execution.admission import AdmissionIdentity, RunAdmission
from daip.application.execution.content_access import require_preview_script_access
from daip.application.knowledge.preparation import PreparationStart
from daip.modules.agents.public import (
    AgentConfig,
    AgentInfo,
    AgentPublicRequest,
    AgentService,
    AssistantApiHistory,
    AssistantApiTurn,
    AssistantConversationInfo,
    AssistantConversations,
    AssistantConversationValue,
    PreviewRequest,
)
from daip.modules.billing.public import lock_billing_admission
from daip.modules.developer.public import DeveloperIdentity, KeyService
from daip.modules.files.public import FileInfo
from daip.modules.identity.public import IdentityService
from daip.modules.knowledge.public import PreparationInfo, PreparedKnowledge, RetrievalState
from daip.modules.knowledge.public import fingerprint as dependency_fingerprint
from daip.modules.models.public import ModelMessage, ModelOptions, ModelRequest
from daip.modules.skills.public import require_frozen_available, resolve_selection
from daip.runtime.contracts import TERMINAL_STATUSES, RunSnapshot
from daip.runtime.runs import RunStore
from daip.shared.errors import AppError
from daip.shared.platform_permissions import require_capability
from daip.shared.principal import Principal

if TYPE_CHECKING:
    from daip.application.agents.execution import AssistantAgentService
    from daip.application.knowledge.preparation import KnowledgePreparation


API_TURN_PAGE_SIZE = 50


@dataclass(frozen=True)
class PublicAgentRound:
    conversation_id: UUID
    result: RunSnapshot | PreparationInfo


class AgentRunService:
    def __init__(
        self,
        agents: AgentService,
        management: AgentManagementService,
        keys: KeyService,
        runs: RunStore,
        identity: IdentityService,
        *,
        admission: RunAdmission,
    ) -> None:
        self._agents, self._management, self._keys, self._runs = (
            agents,
            management,
            keys,
            runs,
        )
        self.identity, self.admission = identity, admission
        self.knowledge: KnowledgePreparation | None = None
        self.execution: AssistantAgentService | None = None
        self.conversations = AssistantConversations()

    @staticmethod
    def public_conversation_id(identity: DeveloperIdentity, request_id: UUID) -> UUID:
        return uuid5(identity.key_id, 'assistant-conversation:' + str(request_id))

    async def _api_turn(
        self, session: AsyncSession, value: AssistantConversationValue, prepared: PreparedKnowledge | None = None
    ) -> int:
        assert self.knowledge is not None
        await self.knowledge.store.ensure_idle(
            session,
            'agent_invocation',
            value.info.agent_id,
            prepared.intent_id if prepared else None,
            conversation_id=value.info.id,
        )
        turns = await self.conversations.turns(session, value.info.id, limit=1)
        if not turns:
            return 1
        latest = await self._runs.resource_snapshot(session, turns[0].run_id, 'agent_invocation', value.info.agent_id)
        if latest.status not in TERMINAL_STATUSES:
            raise AppError('assistant_conversation_busy', '当前会话正在回复，请等待后再发送', 409)
        return turns[0].sequence + 1

    async def preview(
        self,
        session: AsyncSession,
        principal: Principal,
        agent_id: UUID,
        body: PreviewRequest,
        prepared: PreparedKnowledge | None = None,
    ) -> RunSnapshot:
        await lock_billing_admission(session)
        fingerprint = hashlib.sha256(
            json.dumps(
                ['agent_preview', str(agent_id), [message.model_dump() for message in body.messages]],
                ensure_ascii=False,
                separators=(',', ':'),
            ).encode()
        ).hexdigest()
        await self._runs.lock_request(session, principal.id, body.client_request_id)
        # Authorization still applies to idempotent reads after an agent is removed.
        agent = await self._agents.get(session, principal, agent_id)
        existing = await self._runs.existing_request(session, principal.id, body.client_request_id, fingerprint)
        if existing is not None:
            require_preview_script_access(principal, existing)
            return existing
        return await self._admit(
            session,
            agent,
            body,
            caller_id=principal.id,
            request_id=body.client_request_id,
            fingerprint=fingerprint,
            prepared=prepared,
        )

    async def submit_public(
        self, token: str, agent_id: UUID, body: AgentPublicRequest, request_id: UUID
    ) -> tuple[RunSnapshot | PreparationInfo, DeveloperIdentity, UUID]:
        assert self.knowledge is not None
        async with self.knowledge.database.sessions() as session:
            identity = await self._keys.authenticate(session, token)
        try:
            prepared = await self.prepare_knowledge_agent(
                Principal(identity.owner_id, '', False),
                agent_id,
                PreviewRequest(messages=[{'role': 'user', 'content': body.message}], client_request_id=request_id),
                identity,
                response_stream=body.stream,
                api_user=body.user,
                conversation_id=body.conversation_id,
            )
        except AppError as error:
            if error.code in {
                'model_unavailable',
                'agent_version_conflict',
                'skill_unavailable',
                'application_not_found',
                'application_conflict',
            }:
                raise AppError('agent_not_found', 'Agent is unavailable', 404) from None
            raise
        return prepared, identity, body.conversation_id or self.public_conversation_id(identity, request_id)

    async def public_round(
        self, identity: DeveloperIdentity, agent_id: UUID, user: str, client_request_id: UUID, *, cancel: bool = False
    ) -> PublicAgentRound:
        assert self.knowledge is not None
        prep = self.knowledge
        principal = Principal(identity.owner_id, '', False)
        request_id = uuid5(identity.key_id, str(client_request_id))
        async with prep.database.sessions.begin() as session:
            await self._keys.authorize_agent(session, identity, agent_id)
            await self._agents.require_enabled_application(session, principal, agent_id, identity.application_id)
            run = await self._runs.resource_request(
                session,
                owner_id=identity.owner_id,
                request_id=request_id,
                resource_type='agent_invocation',
                resource_id=agent_id,
            )
            if run is not None:
                return await self._public_main_round(session, identity, principal, agent_id, user, run, cancel=cancel)
            if cancel:
                # Finalization acquires the same key lock before admitting the main run.
                await self._keys.authorize_agent(session, identity, agent_id, lock=True)
                await self._agents.require_enabled_application(session, principal, agent_id, identity.application_id)
            row = await prep.store.request_record(session, identity.key_id, request_id)
            if (
                row is None
                or row.resource_type != 'agent_invocation'
                or row.resource_id != agent_id
                or row.key_id != identity.key_id
                or row.application_id != identity.application_id
                or row.dependencies.get('api_user') != user
                or not row.dependencies.get('api_conversation_id')
            ):
                raise AppError('request_not_found', '智能体请求不存在', 404)
            conversation_id = UUID(str(row.dependencies['api_conversation_id']))
            await self.conversations.require(
                session, principal, agent_id, conversation_id, api_owner=(identity.application_id, user)
            )
            if not cancel:
                result = await prep.public_info(session, identity, agent_id, row.id)
                if result.run is not None:
                    await prep.require_run_bases(session, result.run.id, agent_id)
                return PublicAgentRound(conversation_id, result)
            if row.main_run_id is None:
                result = await prep.cancel_public(session, identity, agent_id, row.id)
        if row.main_run_id is not None:
            # The main run appeared while taking the key lock. Release it before locking that run.
            return await self.public_round(identity, agent_id, user, client_request_id, cancel=True)
        await prep.cancel_children_if_terminal(row.id)
        return PublicAgentRound(conversation_id, result)

    async def _public_main_round(
        self,
        session: AsyncSession,
        identity: DeveloperIdentity,
        principal: Principal,
        agent_id: UUID,
        user: str,
        run: RunSnapshot,
        *,
        cancel: bool,
    ) -> PublicAgentRound:
        assert self.knowledge is not None
        await self._keys.authorize_run(
            session, run.id, scope='agents:invoke', agent_id=agent_id, expected_identity=identity, lock=False
        )
        audit = await self.conversations.snapshot(session, run.id)
        conversation_id = audit.execution.api_conversation_id
        if conversation_id is None:
            raise AppError('request_not_found', '智能体请求不存在', 404)
        await self.conversations.require(
            session, principal, agent_id, conversation_id, api_owner=(identity.application_id, user)
        )
        if cancel:
            run, release = await self._runs.cancel(session, run.id, identity.owner_id)
            await self._keys.authorize_run(
                session, run.id, scope='agents:invoke', agent_id=agent_id, expected_identity=identity, lock=False
            )
            if release:
                await self.knowledge.usage.settle(session, run.id, rejected_before_execution=True)
        else:
            await self.knowledge.require_run_bases(session, run.id, agent_id)
        return PublicAgentRound(conversation_id, run)

    @staticmethod
    def _require_output_file(run: RunSnapshot, file_id: UUID) -> None:
        outputs = (run.result or {}).get('output_files')
        if not isinstance(outputs, list) or not any(
            isinstance(item, dict) and item.get('file_id') == str(file_id) for item in outputs
        ):
            raise AppError('file_not_found', '当前回合没有此成果文件', 404)

    async def preview_output_file(
        self, principal: Principal, agent_id: UUID, run_id: UUID, file_id: UUID
    ) -> tuple[FileInfo, bytes]:
        assert self.execution is not None
        files = self.execution.attachments.files

        async def require_preview(session: AsyncSession) -> None:
            current = await self.identity.principal_for_user(session, principal.id)
            require_capability(current, 'agents', 'debug')
            require_capability(current, 'agents', 'execute_skill')
            require_capability(current, 'skills', 'use')
            await self._agents.get(session, current, agent_id)
            run = await self._runs.snapshot(session, run_id, current.id)
            if run.resource_type != 'agent_preview' or run.resource_id != agent_id:
                raise AppError('run_not_found', '调试记录不存在', 404)
            self._require_output_file(run, file_id)

        async with self.execution.database.sessions() as session:
            await require_preview(session)
            ticket = await files.read_ticket(session, principal, file_id)
        content = await files.read_content(ticket)
        async with self.execution.database.sessions() as session:
            await require_preview(session)
            info = await files.require(session, principal, file_id, active=True)
            return info, content

    async def public_output_file(
        self, identity: DeveloperIdentity, agent_id: UUID, user: str, client_request_id: UUID, file_id: UUID
    ) -> tuple[FileInfo, bytes]:
        assert self.execution is not None
        files = self.execution.attachments.files
        principal = Principal(identity.owner_id, '', False)

        async def require_output(session: AsyncSession) -> FileInfo:
            current = await self.public_round(identity, agent_id, user, client_request_id)
            run = current.result.run if isinstance(current.result, PreparationInfo) else current.result
            if run is None or run.status != 'completed':
                raise AppError('file_not_found', '当前回合没有此成果文件', 404)
            self._require_output_file(run, file_id)
            return await files.references.require_scoped_attachment(
                session, principal, file_id, resource_type='agent_chat', resource_id=current.conversation_id
            )

        async with self.execution.database.sessions() as session:
            await require_output(session)
            ticket = await files.read_ticket(session, principal, file_id)
        content = await files.read_content(ticket)
        async with self.execution.database.sessions() as session:
            return await require_output(session), content

    async def _history_principal(
        self,
        session: AsyncSession,
        identity: DeveloperIdentity,
        agent_id: UUID,
        scope: Literal['agents:history_read', 'agents:history_delete'],
        *,
        lock: bool = False,
    ) -> Principal:
        await self._keys.authorize_identity(session, identity, (), scope=scope, lock=lock)
        await self._keys.authorize_agent(session, identity, agent_id, lock=lock)
        principal = Principal(identity.owner_id, '', False)
        agent = await self._agents.get(session, principal, agent_id, lock=lock)
        if agent.application_id != identity.application_id:
            raise AppError('agent_not_found', 'Agent is unavailable', 404)
        return principal

    async def list_public_conversations(
        self, identity: DeveloperIdentity, agent_id: UUID, user: str, before: UUID | None
    ) -> list[AssistantConversationInfo]:
        assert self.knowledge is not None
        async with self.knowledge.database.sessions() as session:
            principal = await self._history_principal(session, identity, agent_id, 'agents:history_read')
            return await self.conversations.list_conversations(
                session, principal, agent_id, before=before, api_owner=(identity.application_id, user)
            )

    async def public_conversation_history(
        self, identity: DeveloperIdentity, agent_id: UUID, conversation_id: UUID, user: str, before: int | None
    ) -> AssistantApiHistory:
        assert self.knowledge is not None
        async with self.knowledge.database.sessions() as session:
            principal = await self._history_principal(session, identity, agent_id, 'agents:history_read')
            conversation = await self.conversations.require(
                session, principal, agent_id, conversation_id, api_owner=(identity.application_id, user)
            )
            turns = await self.conversations.turns(
                session, conversation_id, before=before, limit=API_TURN_PAGE_SIZE + 1
            )
            items = []
            for turn in turns[-API_TURN_PAGE_SIZE:]:
                run = await self._runs.resource_snapshot(session, turn.run_id, 'agent_invocation', agent_id)
                items.append(
                    AssistantApiTurn(
                        sequence=turn.sequence,
                        user_message=turn.content,
                        assistant_message=run.text,
                        status=run.status,
                        created_at=turn.created_at,
                    )
                )
            return AssistantApiHistory(
                conversation=conversation.info,
                turns=items,
                next_before=items[0].sequence if len(turns) > API_TURN_PAGE_SIZE else None,
            )

    async def delete_public_conversation(
        self, identity: DeveloperIdentity, agent_id: UUID, conversation_id: UUID, user: str, expected_version: int
    ) -> None:
        assert self.knowledge is not None
        async with self.knowledge.database.sessions.begin() as session:
            await lock_billing_admission(session)
            principal = await self._history_principal(session, identity, agent_id, 'agents:history_delete', lock=True)
            api_owner = (identity.application_id, user)
            value = await self.conversations.require(
                session, principal, agent_id, conversation_id, lock=True, api_owner=api_owner
            )
            await self._api_turn(session, value)
            await self.conversations.change(
                session, principal, conversation_id, expected_version, remove=True, api_owner=api_owner
            )
            assert self.execution is not None
            await self.execution.attachments.files.references.release_resources(
                session, resource_type='agent_chat', resource_ids=(conversation_id,), actor_id=principal.id
            )

    async def _admit(
        self,
        session: AsyncSession,
        agent: AgentInfo,
        body: PreviewRequest,
        *,
        caller_id: UUID,
        request_id: UUID,
        fingerprint: str,
        identity: DeveloperIdentity | None = None,
        prepared: PreparedKnowledge | None = None,
        conversation: AssistantConversationValue | None = None,
        count_request: bool = True,
    ) -> RunSnapshot:
        await lock_billing_admission(session)
        config = (
            (agent.configuration if agent.enabled else None)
            if identity
            else AgentConfig.model_validate(agent.model_dump(include=set(AgentConfig.model_fields)))
        )
        assert config is not None
        actor = await self.identity.principal_for_user(session, agent.owner_id)
        require_capability(actor, 'agents', 'use' if identity else 'debug')
        if config.knowledge_base_ids:
            require_capability(actor, 'knowledge', 'query')
        if config.skill_slugs:
            require_capability(actor, 'skills', 'use')
        binding = await self._management.validate(session, owner(agent), config, publish=identity is not None)
        # The invocation freezes this version and only writes its own conversation and run.
        await self._agents.get(
            session, owner(agent), agent.id, lock=True, read_only=True, expected_version=agent.version
        )
        selection = await resolve_selection(session, agent.owner_id, config.skill_slugs)
        await require_frozen_available(session, agent.owner_id, selection)
        binding = binding.model_copy(
            update={'max_output_tokens': config.max_tokens, 'options': ModelOptions(temperature=config.temperature)}
        )
        skill_messages = tuple(ModelMessage('system', item.content) for item in selection.revisions)
        messages = (
            *((ModelMessage('system', config.system_prompt),) if config.system_prompt else ()),
            *skill_messages,
            *(ModelMessage(item.role, item.content) for item in body.messages),
        )
        # Retrieval is not wired in this slice. Never await external retrieval while
        # holding application/model/agent or budget SQL locks. The knowledge owner
        # will prepare bounded context outside this admission transaction.
        if config.knowledge_base_ids and prepared is None:
            raise AppError('knowledge_unavailable', '知识检索服务暂不可用', 503)
        if prepared and self.knowledge:
            knowledge_owner = await self.knowledge.knowledge.identity.principal_for_user(session, agent.owner_id)
            await self.knowledge.check(session, prepared, knowledge_owner)
            messages = (*prepared.agent_prefix(), *messages) if conversation else prepared.apply_context(messages)
        if self.execution is None:
            raise AppError('assistant_execution_unavailable', '智能助手执行服务未装配', 503)
        if conversation:
            sequence = await self._api_turn(session, conversation, prepared)
            messages, metadata = await self.execution.prepare(
                session,
                actor,
                conversation,
                binding,
                messages,
                request_id,
                sequence,
                api=True,
                reference_message_index=1 if prepared else None,
            )
        else:
            metadata = self.execution.settings(
                binding, messages, message_ids=tuple(f'{request_id}:{index}' for index in range(len(messages)))
            )
        resource_type = 'agent_invocation' if identity else 'agent_preview'
        request = ModelRequest(
            binding=binding,
            messages=messages,
            required_modules=tuple(
                module
                for module, used in [
                    ('knowledge', bool(config.knowledge_base_ids)),
                    ('skills', bool(config.skill_slugs)),
                ]
                if used
            ),
        )
        run = await self.admission.reserve(
            session,
            identity=AdmissionIdentity(
                owner_id=caller_id, billing_owner_id=agent.owner_id, key_id=identity.key_id if identity else None
            ),
            resource_type=resource_type,
            resource_id=agent.id,
            client_request_id=request_id,
            fingerprint=fingerprint,
            request=request,
            input_token_estimate=metadata.reservation_input_tokens if conversation else None,
            count_request=count_request,
        )
        if conversation:
            await self.conversations.add_turn(
                session,
                actor,
                conversation.info.id,
                request_id,
                body.messages[-1].content,
                run.id,
                metadata.sequence,
                [hit.model_dump(mode='json') for hit in prepared.hits] if prepared else [],
                config.name,
                api=True,
            )
        await self._agents.audit(
            session,
            run_id=run.id,
            agent_id=agent.id,
            owner_id=agent.owner_id,
            config=config,
            skills=selection,
            knowledge=[hit.model_dump(mode='json') for hit in prepared.hits] if prepared else [],
            execution=metadata.model_dump(mode='json'),
        )
        if prepared and self.knowledge:
            knowledge_owner = await self.knowledge.knowledge.identity.principal_for_user(session, agent.owner_id)
            await self.knowledge.bind(session, prepared, knowledge_owner, run.id)
        return run

    async def prepare_knowledge_agent(
        self,
        principal: Principal,
        agent_id: UUID,
        body: PreviewRequest,
        identity: DeveloperIdentity | None = None,
        *,
        response_stream: bool = False,
        api_user: str | None = None,
        conversation_id: UUID | None = None,
    ) -> RunSnapshot | PreparationInfo:
        assert self.knowledge is not None
        prep = self.knowledge
        kind = 'agent_invocation' if identity else 'agent_preview'
        # Keep the private preview's existing fingerprint and caller namespace.
        value = hashlib.sha256(
            json.dumps(
                [kind, str(agent_id), [message.model_dump() for message in body.messages]]
                + ([response_stream, api_user, str(conversation_id) if conversation_id else None] if identity else []),
                ensure_ascii=False,
                separators=(',', ':'),
            ).encode()
        ).hexdigest()
        request_id = uuid5(identity.key_id, str(body.client_request_id)) if identity else body.client_request_id
        namespace = identity.key_id if identity else principal.id
        async with prep.database.sessions.begin() as session:
            await lock_billing_admission(session)
            if identity:
                await self._keys.authorize_agent(session, identity, agent_id, lock=True)
                agent = await self._agents.require_enabled_application(
                    session, principal, agent_id, identity.application_id
                )
            else:
                agent = await self._agents.get(session, principal, agent_id)
            conversation = None
            if identity is not None and api_user is not None:
                api_owner = (identity.application_id, api_user)
                if conversation_id is None:
                    created = await self.conversations.create(
                        session,
                        principal,
                        agent_id,
                        self.public_conversation_id(identity, body.client_request_id),
                        api_owner=api_owner,
                    )
                    conversation_id = created.id
                conversation = await self.conversations.require(
                    session,
                    principal,
                    agent_id,
                    conversation_id,
                    lock=True,
                    api_owner=api_owner,
                )
            config = agent.configuration
            await self._runs.lock_request(session, principal.id, request_id)
            existing = await self._runs.existing_request(session, principal.id, request_id, value)
            if existing:
                if identity:
                    await prep.authorize_public_run(session, identity, agent_id, existing.id)
                else:
                    require_preview_script_access(principal, existing)
                return existing
            intent = await prep.store.existing(session, namespace, request_id, value)
            if intent:
                if identity:
                    return await prep.public_info(session, identity, agent_id, intent.id)
                return prep.store.info(intent)
            if not config.knowledge_base_ids:
                return await self._admit(
                    session,
                    agent,
                    body,
                    caller_id=principal.id,
                    request_id=request_id,
                    fingerprint=value,
                    identity=identity,
                    conversation=conversation,
                )
            if conversation:
                await self._api_turn(session, conversation)
            binding = await self._management.validate(session, owner(agent), config, publish=identity is not None)
            selection = await resolve_selection(session, agent.owner_id, config.skill_slugs)
            dependencies: dict[str, object] = {
                'agent_version': agent.version,
                'config': config.model_dump(mode='json'),
                'skills_hash': dependency_fingerprint([asdict(item) for item in selection.revisions]),
                'main_request': ModelRequest(binding=binding, messages=()).model_dump(mode='json'),
                **({'api_conversation_id': str(conversation.info.id), 'api_user': api_user} if conversation else {}),
            }
            if identity is not None:
                await self._keys.reserve_agent_request(session, identity, agent_id)
                dependencies['inference_rpm_reserved'] = True
            request: dict[str, object] = {
                'query': body.messages[-1].content,
                'top_k': config.knowledge_top_k,
                'body': body.model_dump(mode='json'),
                'runtime_request_id': str(request_id),
                'runtime_fingerprint': value,
            }
            return await prep.start(
                session,
                principal=principal,
                identity=identity,
                body=PreparationStart(
                    owner_id=agent.owner_id,
                    resource_type=kind,
                    resource_id=agent_id,
                    request_id=request_id,
                    value=value,
                    request=request,
                    base_ids=config.knowledge_base_ids,
                    dependencies=dependencies,
                    namespace_id=namespace,
                ),
            )

    async def finalize_knowledge(
        self, session: AsyncSession, state: RetrievalState, prepared: PreparedKnowledge
    ) -> RunSnapshot:
        assert self.knowledge is not None
        principal = await self.knowledge.knowledge.identity.principal_for_user(session, state.actor_id)
        agent = await self._agents.get(session, principal, state.resource_id)
        identity = (
            DeveloperIdentity(state.application_id, state.key_id, state.owner_id)
            if state.key_id is not None and state.application_id is not None
            else None
        )
        config = (
            (agent.configuration if agent.enabled else None)
            if identity
            else AgentConfig.model_validate(agent.model_dump(include=set(AgentConfig.model_fields)))
        )
        if (
            config is None
            or agent.version != state.dependencies['agent_version']
            or config.model_dump(mode='json') != state.dependencies['config']
        ):
            raise AppError('knowledge_preparation_stale', '智能体配置已变化', 409)
        selection = await resolve_selection(session, agent.owner_id, config.skill_slugs)
        if dependency_fingerprint([asdict(item) for item in selection.revisions]) != state.dependencies['skills_hash']:
            raise AppError('knowledge_preparation_stale', '技能依赖已变化', 409)
        conversation = None
        if identity and state.dependencies.get('api_conversation_id'):
            conversation = await self.conversations.require(
                session,
                principal,
                agent.id,
                UUID(str(state.dependencies['api_conversation_id'])),
                lock=True,
                api_owner=(identity.application_id, str(state.dependencies['api_user'])),
            )
        return await self._admit(
            session,
            agent,
            PreviewRequest.model_validate(state.request['body']),
            caller_id=state.actor_id,
            request_id=UUID(state.request['runtime_request_id']),
            fingerprint=state.request['runtime_fingerprint'],
            identity=identity,
            prepared=prepared,
            conversation=conversation,
            count_request=state.dependencies.get('inference_rpm_reserved') is not True,
        )

    async def check_knowledge_dependencies(self, session: AsyncSession, state: RetrievalState) -> None:
        assert self.knowledge is not None
        principal = await self.knowledge.knowledge.identity.principal_for_user(session, state.owner_id)
        agent = await self._agents.get(session, principal, state.resource_id)
        config = (
            (agent.configuration if agent.enabled else None)
            if state.key_id
            else AgentConfig.model_validate(agent.model_dump(include=set(AgentConfig.model_fields)))
        )
        if (
            config is None
            or agent.version != state.dependencies['agent_version']
            or config.model_dump(mode='json') != state.dependencies['config']
        ):
            raise AppError('knowledge_preparation_stale', '智能体配置已变化', 409)
        selection = await resolve_selection(session, agent.owner_id, config.skill_slugs)
        if dependency_fingerprint([asdict(item) for item in selection.revisions]) != state.dependencies['skills_hash']:
            raise AppError('knowledge_preparation_stale', '技能依赖已变化', 409)
