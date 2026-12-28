"""Assistant responses must only execute structured tool calls, including during recovery."""

import json
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest

from daip.application.agents.tool_provider import AssistantToolProvider
from daip.modules.models.public import AgentModelMessage, ModelDelta, ModelMessage, ModelToolCall

LEAK = (
    '<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name=“run_skill_script”>'
    '<｜｜DSML｜｜ parameter name=“args”>["贵阳","南宁","明天","–start","14:46"]'
    '</｜｜DSML｜｜ parameter></｜｜DSML｜｜ invoke></｜｜DSML｜｜ calls>'
)
REQUEST = (ModelMessage('user', '查贵阳到南宁'), ModelMessage('user', '你查一下明天的'))
CALL = ModelToolCall(
    id='native-1',
    name='run_skill_script',
    arguments=json.dumps(
        {'skill': '12306-train-query', 'script': 'scripts/train_query.py', 'args': ['贵阳', '南宁', '明天']}
    ),
)


class Provider:
    def __init__(self, *deltas: ModelDelta) -> None:
        self.deltas = deltas

    async def validate(self) -> None:
        return None

    async def stream(self, messages: tuple[ModelMessage, ...]) -> AsyncIterator[ModelDelta]:
        yield ModelDelta(text='plain', finish_reason='stop')

    async def stream_agent(
        self, messages: tuple[AgentModelMessage, ...], tools: tuple[dict[str, object], ...]
    ) -> AsyncIterator[ModelDelta]:
        for delta in self.deltas:
            yield delta


@pytest.mark.parametrize('marker', [LEAK * 2, '<|DSML|function_calls>bad', '<｜DSML｜invoke name="test">'])
async def test_split_markup_retries_once_with_original_request(marker: str) -> None:
    provider = Provider(*(ModelDelta(text=char) for char in marker), ModelDelta(finish_reason='stop', output_tokens=19))
    script = AsyncMock(return_value={'output': '贵阳北到南宁东 252元'})
    followup = AsyncMock(
        side_effect=[
            (AgentModelMessage(role='assistant', tool_calls=(CALL,)), 'stop'),
            (AgentModelMessage(role='assistant', content='已查到明天的车次。'), 'stop'),
        ]
    )
    assistant = AssistantToolProvider(provider, followup, script=(script, '技能说明'))
    deltas = [delta async for delta in assistant.stream(REQUEST)]
    assert ''.join(delta.text for delta in deltas) == '已查到明天的车次。'
    assert [delta.finish_reason for delta in deltas if delta.finish_reason] == ['stop']
    assert [delta.output_tokens for delta in deltas if delta.output_tokens] == [19]
    assert [item.args[1] for item in followup.await_args_list] == [0, 1]
    retry = followup.await_args_list[0].args[0]
    assert [message.content for message in retry[-2:]] == [item.content for item in REQUEST]
    assert all('14:46' not in message.content for message in retry)
    script.assert_awaited_once_with(CALL)


async def test_second_malformed_reply_stops_without_running_text_as_code() -> None:
    provider = Provider(ModelDelta(text='查询中\n<｜'), ModelDelta(text=LEAK[2:], finish_reason='stop'))
    script = AsyncMock()
    followup = AsyncMock(return_value=(AgentModelMessage(role='assistant', content=LEAK), 'stop'))
    assistant = AssistantToolProvider(provider, followup, script=(script, '技能说明'))
    result = ''.join([delta.text async for delta in assistant.stream(REQUEST)])
    assert '查询中' in result and '未执行工具' in result
    assert 'DSML' not in result and '14:46' not in result
    script.assert_not_awaited()
    followup.assert_awaited_once()


async def test_native_call_wins_and_malformed_followup_uses_completed_output() -> None:
    provider = Provider(
        ModelDelta(text=LEAK, finish_reason='stop', result={'tool_calls': [CALL.model_dump()]}),
    )
    script = AsyncMock(return_value={'output': '|贵阳北|南宁北|233元|\n|贵阳北|南宁东|252元|'})
    followup = AsyncMock(
        return_value=(AgentModelMessage(role='assistant', content=LEAK, reasoning_content=LEAK), 'stop')
    )
    assistant = AssistantToolProvider(provider, followup, script=(script, '技能说明'))
    deltas = [delta async for delta in assistant.stream(REQUEST)]
    response = ''.join(delta.text + delta.reasoning for delta in deltas)
    assert '233元' in response and '252元' in response
    assert 'DSML' not in response and 'run_skill_script' not in response
    followup.assert_awaited_once()
    assert followup.await_args_list[0].args[1] == 1
    script.assert_awaited_once_with(CALL)


async def test_unrelated_markup_and_short_prefix_stream_losslessly() -> None:
    provider = Provider(
        ModelDelta(text='a <'),
        ModelDelta(text=' b 和 <|'),
        ModelDelta(text='other|>，DSML 示例 <｜'),
        ModelDelta(finish_reason='stop'),
    )
    followup = AsyncMock()
    deltas = [delta async for delta in AssistantToolProvider(provider, followup).stream(REQUEST)]
    assert ''.join(delta.text for delta in deltas) == 'a < b 和 <|other|>，DSML 示例 <｜'
    assert deltas[0].text == 'a '
    followup.assert_not_awaited()
