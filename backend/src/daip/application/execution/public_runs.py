"""Public calls use the same Run/outbox and personal usage reservation as chat."""

import hashlib
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from daip.application.execution.admission import AdmissionIdentity, RunAdmission
from daip.modules.billing.public import UsageService, lock_billing_admission
from daip.modules.developer.public import DeveloperIdentity, KeyService
from daip.modules.models.public import (
    IMAGE_TOKEN_RESERVATION,
    AgentModelMessage,
    ModelMessage,
    ModelOptions,
    ModelRequest,
    ModelService,
    estimate_tool_schemas,
)
from daip.runtime.contracts import RunSnapshot
from daip.runtime.runs import RunStore
from daip.shared.errors import AppError


def _has_agent_output(run: RunSnapshot) -> bool:
    # Publication commits the file references and the non-empty list together.
    # The script status can lag publication or describe a later tool call.
    files = (run.result or {}).get('output_files')
    return run.resource_type == 'agent_invocation' and isinstance(files, list) and bool(files)


class PublicRunService:
    def __init__(
        self, keys: KeyService, models: ModelService, usage: UsageService, runs: RunStore, *, admission: RunAdmission
    ) -> None:
        self._keys, self._models, self._usage, self._runs = keys, models, usage, runs
        self.admission = admission

    async def cancel(self, session: AsyncSession, run_id: UUID, owner_id: UUID, *, disconnected: bool = False) -> None:
        _, release = await self._runs.cancel(
            session, run_id, owner_id, keep_running_if=_has_agent_output if disconnected else None
        )
        if release:
            await self._usage.settle(session, run_id, rejected_before_execution=True)

    async def admit(
        self,
        session: AsyncSession,
        token: str,
        *,
        model_id: UUID,
        operation: str,
        messages: tuple[ModelMessage, ...],
        options: dict[str, object],
        agent_messages: tuple[AgentModelMessage, ...] = (),
        tools: tuple[dict[str, object], ...] = (),
    ) -> tuple[RunSnapshot, DeveloperIdentity]:
        await lock_billing_admission(session)
        identity = await self._keys.authenticate(session, token, lock=True, scope='models:invoke')
        await self._keys.authorize_identity(session, identity, [model_id], scope='models:invoke', lock=True)
        key = await self._keys.info_for_identity(session, identity)
        if key is None or model_id not in key.model_ids:
            raise AppError('model_not_found', 'Model is unavailable', 404)
        try:
            binding = await self._models.bindings.resolve(session, model_id)
        except AppError:
            raise AppError('model_not_found', 'Model is unavailable', 404) from None
        if binding.model_type != operation:
            raise AppError('model_not_found', 'Model is unavailable', 404)
        requested_max_tokens = options.pop('max_tokens', binding.max_output_tokens)
        assert isinstance(requested_max_tokens, int)
        binding = binding.model_copy(
            update={
                'options': ModelOptions.model_validate(options),
                'max_output_tokens': min(requested_max_tokens, binding.max_output_tokens),
            }
        )
        if not binding.vision_enabled and any(message.image_count for message in agent_messages):
            raise AppError('unsupported_capability', 'Selected model does not support image input', 400)
        request = ModelRequest(binding=binding, messages=messages, agent_messages=agent_messages, tools=tools)
        embedding_inputs = binding.options.embedding_token_inputs
        input_estimate = sum(map(len, embedding_inputs)) if embedding_inputs else None
        if agent_messages:
            input_estimate = sum(
                len(message.content.encode())
                + 16
                + len(message.reasoning_content.encode())
                + message.media_count * IMAGE_TOKEN_RESERVATION
                + sum(
                    len(call.arguments.encode()) + len(call.name.encode()) + len(call.id.encode())
                    for call in message.tool_calls
                )
                for message in agent_messages
            ) + estimate_tool_schemas(tools)
        run = await self.admission.reserve(
            session,
            identity=AdmissionIdentity(
                owner_id=identity.owner_id, billing_owner_id=identity.owner_id, key_id=identity.key_id
            ),
            resource_type='public',
            resource_id=identity.application_id,
            client_request_id=uuid4(),
            fingerprint=hashlib.sha256(request.model_dump_json().encode()).hexdigest(),
            request=request,
            input_token_estimate=input_estimate,
        )
        return run, identity
