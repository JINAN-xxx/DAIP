"""Translate assistant skill calls through the native model tool protocol."""

import asyncio
import json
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

ToolReply = Callable[[ModelToolCall], Awaitable[dict[str, object]]]
Followup = Callable[
    [tuple[AgentModelMessage, ...], int, tuple[dict[str, object], ...]],
    Awaitable[tuple[AgentModelMessage, str]],
]
T = TypeVar('T')
_TOOL_SCHEMA: dict[str, object] = {
    'type': 'function',
    'function': {
        'name': 'run_skill_script',
        'description': '运行本轮绑定技能中的 Python、Shell 或 Node.js 脚本。附件只读，按提示中的路径读取，需交付的文件写入 outputs/。',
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


def _fallback_reply(results: list[dict[str, object]]) -> str:
    sections = []
    for result in results:
        output, files, error = result.get('output'), result.get('files'), result.get('error')
        if isinstance(output, str) and output.strip():
            sections.append(output.strip())
        if files:
            sections.append('技能已生成文件，可从本条消息下载。')
        if isinstance(error, str):
            sections.append(f'技能执行失败。{error}')
    if not sections:
        return '技能已执行，脚本未返回文本或文件。'
    return '模型未生成最终答复。以下是已完成的技能步骤返回的结果。\n\n' + '\n\n---\n\n'.join(sections)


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
        first = AgentModelMessage(role='assistant', content=text, reasoning_content=reasoning, tool_calls=calls)
        async for delta in self._follow_calls(wire, first):
            yield delta

    async def _follow_calls(
        self, wire: tuple[AgentModelMessage, ...], first: AgentModelMessage
    ) -> AsyncIterator[ModelDelta]:
        reply = [first]
        calls = first.tool_calls
        results: list[dict[str, object]] = []
        used = 0
        while calls:
            remaining = MAX_SCRIPT_CALLS - used
            permitted, skipped = calls[:remaining], calls[remaining:]
            for call in permitted:
                values: list[dict[str, object]] = []
                async for activity in _activity(self.invoke(call), values):
                    yield activity
                results.append(values[0])
                reply.append(
                    AgentModelMessage(
                        role='tool', content=json.dumps(values[0], ensure_ascii=False), tool_call_id=call.id
                    )
                )
            if skipped:
                skipped_result = json.dumps(
                    {'skipped': True, 'error': '本轮技能脚本调用额度已用完'}, ensure_ascii=False
                )
                reply.extend(
                    AgentModelMessage(role='tool', content=skipped_result, tool_call_id=call.id) for call in skipped
                )
            used += len(permitted)
            tools = (_TOOL_SCHEMA,) if used < MAX_SCRIPT_CALLS else ()
            completions: list[tuple[AgentModelMessage, str]] = []
            try:
                async for activity in _activity(self.followup(wire + tuple(reply), used, tools), completions):
                    yield activity
            except AppError as error:
                if error.code != 'assistant_script_reply_failed' or not any(
                    result.get('output') or result.get('files') for result in results
                ):
                    raise
                completions.append((AgentModelMessage(role='assistant'), 'stop'))
            message, finish = completions[0]
            calls = message.tool_calls if tools else ()
            if calls:
                reply.append(message)
                if message.reasoning_content:
                    yield ModelDelta(reasoning=message.reasoning_content)
                continue
            content = message.content or ''
            if not content.strip():
                content = ('\n\n' if first.content.strip() else '') + _fallback_reply(results)
            if skipped:
                content += f'\n\n已达到本轮技能调用上限，另有 {len(skipped)} 项调用未执行。'
            yield ModelDelta(
                text=content,
                reasoning=message.reasoning_content or '',
                finish_reason=cast("Literal['stop', 'length']", finish),
            )
