"""Execute assistant tools through the native model tool protocol."""

import asyncio
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from http import HTTPStatus
from typing import Literal, TypeVar, cast

from daip.application.agents.skill_scripts import MAX_SCRIPT_CALLS
from daip.modules.models.public import (
    PROVIDER_BILLING_CODES,
    AgentModelMessage,
    AgentModelProvider,
    ModelDelta,
    ModelMessage,
    ModelProvider,
    ModelToolCall,
    ProviderError,
)
from daip.shared.errors import AppError
from daip.shared.time import platform_time, utcnow

ToolReply = Callable[[ModelToolCall], Awaitable[dict[str, object]]]
Followup = Callable[
    [tuple[AgentModelMessage, ...], int, tuple[dict[str, object], ...], bool],
    Awaitable[tuple[AgentModelMessage, str]],
]
T = TypeVar('T')
_TIME_TOOL = 'get_current_time'
_SCRIPT_TOOL = 'run_skill_script'
_TIME_SCHEMA: dict[str, object] = {
    'type': 'function',
    'function': {
        'name': _TIME_TOOL,
        'description': '读取此刻的北京时间。用户询问当前日期或时间时使用，无需参数。',
        'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    },
}
_SCRIPT_SCHEMA: dict[str, object] = {
    'type': 'function',
    'function': {
        'name': _SCRIPT_TOOL,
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


_DSML = re.compile(r'</?\|{1,2}DSML\|{1,2}', re.IGNORECASE)
_DSML_STARTS = ('<|DSML|', '<||DSML|', '</|DSML|', '</||DSML|')
_RETRY_INSTRUCTION = (
    '上一次模型把工具请求写成了正文，工具尚未执行。请依据用户原话通过原生 tool_calls 重新请求工具。'
    '只使用用户明确提出的条件，勿把工具标记、参数或调试信息写入正文。'
)
_INVALID_CALL = '模型未能发出有效的工具请求，本次未执行工具。请重试。'


class _ToolText:
    """Withhold possible marker prefixes across deltas. Text never authorizes a tool."""

    def __init__(self) -> None:
        self.pending = ''
        self.blocked = False

    def feed(self, text: str, *, final: bool = False) -> str:
        if self.blocked:
            return ''
        value = self.pending + text
        self.pending = ''
        normalized = value.replace('｜', '|')
        match = _DSML.search(normalized)
        if match:
            self.blocked = True
            return value[: match.start()]
        start = normalized.rfind('<')
        if not final and start >= 0 and any(marker.startswith(normalized[start:].upper()) for marker in _DSML_STARTS):
            self.pending = value[start:]
            return value[:start]
        return value


def _native_calls(terminal: ModelDelta) -> tuple[ModelToolCall, ...]:
    raw_calls = (terminal.result or {}).get('tool_calls', [])
    if not isinstance(raw_calls, list):
        raise ProviderError(reason='invalid_response')
    return tuple(ModelToolCall.model_validate(row) for row in raw_calls)


def _followup_content(message: AgentModelMessage) -> AgentModelMessage:
    # An invalid final response should fall back to the completed tools, not re-run them.
    if _DSML.search(message.content.replace('｜', '|')):
        return message.model_copy(update={'content': ''})
    return message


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


def _time_reply(call: ModelToolCall) -> dict[str, object]:
    try:
        if json.loads(call.arguments) == {}:
            return dict(platform_time(utcnow()))
    except (ValueError, RecursionError):
        pass
    return {'error': '查询当前时间无需传参'}


def _fallback_reply(results: list[dict[str, object]]) -> str:
    sections = []
    for result in results:
        output, files, error = result.get('output'), result.get('files'), result.get('error')
        if isinstance(output, str) and output.strip():
            sections.append(output.strip())
        if isinstance(current_datetime := result.get('current_datetime'), str):
            sections.append(f'当前北京时间为 {current_datetime}。')
        if files:
            sections.append('技能已生成文件，可从本条消息下载。')
        if isinstance(error, str):
            sections.append(f'技能执行失败。{error}')
    if not sections:
        return '技能已执行，脚本未返回文本或文件。'
    return '模型未生成最终答复。以下是已完成的工具返回的结果。\n\n' + '\n\n---\n\n'.join(sections)


def _final_delta(
    message: AgentModelMessage,
    finish: str,
    first: AgentModelMessage,
    results: list[dict[str, object]],
    skipped_scripts: int,
) -> ModelDelta:
    content = message.content or ''
    if not content.strip():
        content = ('\n\n' if first.content.strip() else '') + _fallback_reply(results)
    if skipped_scripts:
        content += f'\n\n已达到本轮技能调用上限，另有 {skipped_scripts} 项调用未执行。'
    return ModelDelta(
        text=content,
        reasoning=message.reasoning_content or '',
        finish_reason=cast("Literal['stop', 'length']", finish),
    )


class AssistantToolProvider:
    def __init__(
        self, provider: ModelProvider, followup: Followup, *, script: tuple[ToolReply, str] | None = None
    ) -> None:
        self.provider, self.followup, self.script = provider, followup, script

    def _tools(self, script_calls: int, time_used: bool) -> tuple[dict[str, object], ...]:
        clock = () if time_used else (_TIME_SCHEMA,)
        scripts = (_SCRIPT_SCHEMA,) if self.script is not None and script_calls < MAX_SCRIPT_CALLS else ()
        return clock + scripts

    async def validate(self) -> str | None:
        return await self.provider.validate()

    async def stream(self, messages: tuple[ModelMessage, ...]) -> AsyncIterator[ModelDelta]:
        wire = tuple(_wire(message) for message in messages)
        if self.script is not None:
            wire = (_wire(ModelMessage('system', self.script[1])), *wire)
        provider = cast('AgentModelProvider', self.provider)
        terminal: ModelDelta | None = None
        emitted = False
        text, reasoning = '', ''
        content_filter, reasoning_filter = _ToolText(), _ToolText()
        try:
            async for delta in provider.stream_agent(wire, self._tools(0, False)):
                emitted = True
                final = delta.finish_reason is not None
                visible = content_filter.feed(delta.text, final=final)
                thought = reasoning_filter.feed(delta.reasoning, final=final)
                text += visible
                reasoning += delta.reasoning
                if final:
                    terminal = delta
                yield replace(
                    delta,
                    text=visible,
                    reasoning=thought,
                    activity=delta.activity or bool((delta.text or delta.reasoning) and not (visible or thought)),
                    finish_reason=None,
                    result=None if final else delta.result,
                )
        except ProviderError as error:
            if (
                self.script is not None
                or emitted
                or error.code in PROVIDER_BILLING_CODES
                or not error.definitive_rejection
                or error.upstream_status not in {HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY}
            ):
                raise
            current = platform_time(utcnow())['current_datetime']
            context = ModelMessage('system', f'平台当前北京时间为 {current}。')
            async for delta in self.provider.stream((context, *messages)):
                yield delta
            return
        if terminal is None:
            return
        calls = _native_calls(terminal)
        if not calls and not content_filter.blocked:
            yield ModelDelta(finish_reason=terminal.finish_reason)
            return
        if not calls:
            # Only retry before any tool ran. Step zero uses the normal metered child-run path.
            retry = (AgentModelMessage(role='system', content=_RETRY_INSTRUCTION), *wire)
            recovered: list[tuple[AgentModelMessage, str]] = []
            async for activity in _activity(self.followup(retry, 0, self._tools(0, False), False), recovered):
                yield activity
            message, _ = recovered[0]
            calls = message.tool_calls
            if not calls:
                yield ModelDelta(text=('\n\n' if text.strip() else '') + _INVALID_CALL, finish_reason='stop')
                return
            reasoning = message.reasoning_content
        first = AgentModelMessage(role='assistant', content=text, reasoning_content=reasoning, tool_calls=calls)
        async for delta in self._follow_calls(wire, first):
            yield delta

    async def _follow_calls(
        self, wire: tuple[AgentModelMessage, ...], first: AgentModelMessage
    ) -> AsyncIterator[ModelDelta]:
        reply = [first]
        calls = first.tool_calls
        results: list[dict[str, object]] = []
        script_calls, time_used = 0, False
        step = 0
        while calls:
            skipped_scripts = 0
            for call in calls:
                if call.name == _TIME_TOOL and not time_used:
                    time_used = True
                    value = _time_reply(call)
                    results.append(value)
                elif call.name == _SCRIPT_TOOL and self.script is not None and script_calls < MAX_SCRIPT_CALLS:
                    script_calls += 1
                    values: list[dict[str, object]] = []
                    async for activity in _activity(self.script[0](call), values):
                        yield activity
                    value = values[0]
                    results.append(value)
                elif call.name == _SCRIPT_TOOL:
                    skipped_scripts += 1
                    value = {'skipped': True, 'error': '本轮技能脚本调用额度已用完'}
                else:
                    value = {'error': '本轮已查询过当前时间，请使用已有结果'}
                reply.append(
                    AgentModelMessage(role='tool', content=json.dumps(value, ensure_ascii=False), tool_call_id=call.id)
                )
            step += 1
            tools = self._tools(script_calls, time_used)
            completions: list[tuple[AgentModelMessage, str]] = []
            try:
                async for activity in _activity(
                    self.followup(wire + tuple(reply), step, tools, script_calls > 0), completions
                ):
                    yield activity
            except AppError as error:
                if error.code not in {'assistant_script_reply_failed', 'assistant_tool_reply_failed'} or not any(
                    result.get('output') or result.get('files') or result.get('current_datetime') for result in results
                ):
                    raise
                completions.append((AgentModelMessage(role='assistant'), 'stop'))
            message, finish = completions[0]
            message = _followup_content(message)
            calls = message.tool_calls if tools else ()
            visible_reasoning = _ToolText().feed(message.reasoning_content, final=True)
            if calls:
                reply.append(message)
                if visible_reasoning:
                    yield ModelDelta(reasoning=visible_reasoning)
                continue
            message = message.model_copy(update={'reasoning_content': visible_reasoning})
            yield _final_delta(message, finish, first, results, skipped_scripts)
            return
