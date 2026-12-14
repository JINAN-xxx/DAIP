"""Translate assistant skill calls through the native model tool protocol."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Literal, TypeVar, cast

from daip.application.agents.skill_scripts import MAX_SCRIPT_CALLS
from daip.modules.models.public import (
    AgentModelMessage,
    AgentModelProvider,
    ModelDelta,
    ModelMessage,
    ModelProvider,
    ModelToolCall,
    ProviderError,
)
from daip.shared.errors import AppError

ToolReply = Callable[[ModelToolCall], Awaitable[str]]
Followup = Callable[[tuple[AgentModelMessage, ...]], Awaitable[tuple[str, str, str]]]
T = TypeVar('T')
_TOOL_SCHEMA: dict[str, object] = {
    'type': 'function',
    'function': {
        'name': 'run_skill_script',
        'description': '运行本轮绑定技能中的 Python 或 Shell 脚本。附件只读，按提示中的路径读取，需交付的文件写入 outputs/。',
        'parameters': {
            'type': 'object',
            'properties': {
                'skill': {'type': 'string', 'description': '技能标识'},
                'script': {'type': 'string', 'description': '技能包内脚本相对路径'},
                'args': {'type': 'array', 'items': {'type': 'string'}, 'description': '传给脚本的参数'},
            },
            'required': ['skill', 'script'],
            'additionalProperties': False,
        },
    },
}


async def _activity(operation: Awaitable[T], result: list[T]) -> AsyncIterator[ModelDelta]:
    future = asyncio.ensure_future(operation)
    try:
        while not future.done():
            done, _ = await asyncio.wait((future,), timeout=0.25)
            if not done:
                yield ModelDelta(activity=True)
        result.append(future.result())
    finally:
        if not future.done():
            future.cancel()
            await asyncio.gather(future, return_exceptions=True)


def _wire(message: ModelMessage) -> AgentModelMessage:
    if message.images:
        return AgentModelMessage.model_validate(
            {
                'role': message.role,
                'content_parts': [
                    {'type': 'text', 'text': message.content},
                    *({'type': 'image_url', 'image_url': {'url': image.data_url}} for image in message.images),
                ],
            }
        )
    return AgentModelMessage(role=message.role, content=message.content)


class AssistantScriptProvider:
    def __init__(self, provider: ModelProvider, invoke: ToolReply, followup: Followup, context: str) -> None:
        self.provider, self.invoke, self.followup, self.context = provider, invoke, followup, context

    async def validate(self) -> str | None:
        return await self.provider.validate()

    async def stream(self, messages: tuple[ModelMessage, ...]) -> AsyncIterator[ModelDelta]:
        wire = (_wire(ModelMessage('system', self.context)), *(_wire(message) for message in messages))
        provider = cast('AgentModelProvider', self.provider)
        terminal: ModelDelta | None = None
        text, reasoning = '', ''
        async for delta in provider.stream_agent(wire, (_TOOL_SCHEMA,)):
            text += delta.text
            reasoning += delta.reasoning
            if delta.finish_reason is not None:
                terminal = delta
                yield replace(delta, finish_reason=None, result=None)
            else:
                yield delta
        if terminal is None:
            return
        raw_calls = (terminal.result or {}).get('tool_calls', [])
        if not isinstance(raw_calls, list):
            raise ProviderError(reason='invalid_response')
        calls = tuple(ModelToolCall.model_validate(row) for row in raw_calls)
        if not calls:
            yield ModelDelta(finish_reason=terminal.finish_reason)
            return
        if len(calls) > MAX_SCRIPT_CALLS:
            raise AppError('assistant_script_limit', '本轮技能脚本调用次数超过上限', 422)
        reply = [AgentModelMessage(role='assistant', content=text, reasoning_content=reasoning, tool_calls=calls)]
        for call in calls:
            values: list[str] = []
            async for activity in _activity(self.invoke(call), values):
                yield activity
            reply.append(AgentModelMessage(role='tool', content=values[0], tool_call_id=call.id))
        completions: list[tuple[str, str, str]] = []
        async for activity in _activity(self.followup(wire + tuple(reply)), completions):
            yield activity
        content, reason, finish = completions[0]
        yield ModelDelta(text=content, reasoning=reason, finish_reason=cast("Literal['stop', 'length']", finish))
