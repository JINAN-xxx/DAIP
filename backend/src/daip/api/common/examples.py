"""Copyable examples checked against the same registered request DTOs as OpenAPI."""

import json
from typing import Any

from fastapi.routing import APIRoute, RouteContext
from pydantic import BaseModel

MODEL = '00000000-0000-4000-8000-000000000001'
FILE = '00000000-0000-4000-8000-000000000002'

# These are recipe data, not a second endpoint/schema inventory. The generator rejects
# a missing endpoint or a payload that no longer validates against its real DTO.
EXAMPLE_BODIES: dict[tuple[str, str], dict[str, Any]] = {
    ('knowledge', 'create'): {'name': '个人知识库', 'embed_model_id': MODEL},
    ('knowledge', 'patch'): {'name': '更新名称'},
    ('knowledge', 'create_folder'): {'name': '资料'},
    ('knowledge', 'patch_folder'): {'name': '更新目录'},
    ('knowledge', 'import_documents'): {'file_ids': [FILE]},
    ('knowledge', 'query'): {'query': '资料中的主要结论是什么？'},
    ('knowledge', 'rechunk'): {'chunk_size': 1000, 'chunk_overlap': 200},
    ('skills', 'prepare'): {'file_id': FILE},
    ('skills', 'status'): {'status': 'disabled'},
    ('chat', 'chat'): {'model': MODEL, 'messages': [{'role': 'user', 'content': '你好'}], 'stream': True},
    ('response_api', 'create_response'): {'model': MODEL, 'input': '你好', 'store': False, 'stream': True},
    ('embeddings', 'embeddings'): {'model': MODEL, 'input': ['资料文本']},
    ('rerank', 'rerank'): {'model': MODEL, 'query': '问题', 'documents': ['候选文本']},
    ('agents', 'chat'): {
        'user': 'customer-123',
        'message': '请查询当前北京时间，按已绑定的报告技能生成文件。',
        'stream': True,
        'stream_options': {'include_progress': True, 'include_usage': True},
    },
    ('agents', 'cancel_preparation'): {},
    ('agents', 'cancel_api_request'): {'user': 'customer-123'},
    ('mcp', 'streamable_http'): {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}},
}

ASSISTANT_QUERY_ARGS = {
    'api_request_status': ('  --get', '  --data-urlencode "user=$END_USER"'),
    'download_agent_output': (
        '  --get',
        '  --data-urlencode "user=$END_USER"',
        '  --output "${OUTPUT_PATH:-report.txt}"',
    ),
    'list_api_conversations': ('  --get', '  --data-urlencode "user=$END_USER"'),
    'api_conversation_history': ('  --get', '  --data-urlencode "user=$END_USER"'),
    'delete_api_conversation': (
        '  --get',
        '  --data-urlencode "user=$END_USER"',
        '  --data-urlencode "expected_version=$EXPECTED_VERSION"',
    ),
}

TITLES = {
    ('files', 'upload'): '上传单个文件',
    ('files', 'page'): '文件列表',
    ('files', 'get'): '文件元数据',
    ('files', 'content'): '下载文件',
    ('files', 'remove'): '回收文件',
    ('files', 'restore'): '恢复文件',
    ('knowledge', 'create'): '创建知识库',
    ('knowledge', 'page'): '知识库列表',
    ('knowledge', 'get'): '知识库详情',
    ('knowledge', 'patch'): '修改知识库',
    ('knowledge', 'folders'): '目录列表',
    ('knowledge', 'get_folder'): '目录详情',
    ('knowledge', 'create_folder'): '创建目录',
    ('knowledge', 'patch_folder'): '修改目录',
    ('knowledge', 'documents'): '文档列表',
    ('knowledge', 'import_documents'): '文件入库',
    ('knowledge', 'query'): '知识检索',
    ('knowledge', 'remove_base'): '删除知识库',
    ('knowledge', 'rebuild'): '重建知识索引',
    ('knowledge', 'rechunk'): '重新切片文档',
    ('knowledge', 'remove_document'): '删除知识文档',
    ('knowledge', 'download'): '下载知识文档原文件',
    ('knowledge', 'preview'): '预览知识文档',
    ('knowledge', 'remove_folder'): '删除知识目录',
    ('skills', 'prepare'): '预检个人技能',
    ('skills', 'confirm'): '确认技能版本',
    ('skills', 'page'): '个人技能列表',
    ('skills', 'get'): '个人技能详情',
    ('skills', 'status'): '启停个人技能',
    ('skills', 'remove'): '删除个人技能',
    ('skills', 'versions'): '不可变修订列表',
    ('skills', 'revision'): '不可变修订详情',
    ('skills', 'content'): '下载修订原始包',
    ('operations', 'page'): '操作列表',
    ('operations', 'get'): '查询操作',
    ('operations', 'cancel'): '请求取消操作',
    ('models', 'models'): '查询允许的模型',
    ('models', 'retrieve_model'): '查询授权模型详情',
    ('chat', 'chat'): '对话生成（Chat Completions）',
    ('response_api', 'create_response'): '对话生成（Responses）',
    ('embeddings', 'embeddings'): '向量生成',
    ('rerank', 'rerank'): '文本排序',
    ('agents', 'chat'): '调用智能体',
    ('agents', 'preparation'): '智能体准备状态',
    ('agents', 'cancel_preparation'): '取消智能体准备',
}


def _assistant_response_examples(operation: dict[str, Any]) -> None:
    response = operation['responses']['200']['content']
    common = {
        'id': 'chatcmpl-11111111111141118111111111111111',
        'created': 1797501600,
        'model': MODEL,
        'conversation_id': '00000000-0000-4000-8000-000000000003',
    }
    output = {
        'skill_execution': 'completed',
        'output_files': [{'file_id': FILE, 'original_filename': 'report.txt', 'mime': 'text/plain', 'size': 9}],
    }
    chunk = {**common, 'object': 'chat.completion.chunk'}

    def event(**fields: object) -> str:
        return 'data: ' + json.dumps({**chunk, **fields}, ensure_ascii=False)

    json_examples = response['application/json']['examples'] = {}
    stream_examples = response['text/event-stream']['examples'] = {}
    for name, summary, text, details, usage in (
        (
            'report',
            '已生成报告',
            '已按北京时间生成报告。',
            output,
            {'prompt_tokens': 51, 'completion_tokens': 9, 'total_tokens': 60},
        ),
        (
            'no_script_permission',
            '缺少脚本执行权限，仅返回文字',
            '可以提供报表填写说明。',
            {},
            {'prompt_tokens': 17, 'completion_tokens': 3, 'total_tokens': 20},
        ),
    ):
        message = {'role': 'assistant', 'content': text}
        json_examples[name] = {
            'summary': summary,
            'value': {
                **common,
                'object': 'chat.completion',
                'choices': [{'index': 0, 'message': message, 'finish_reason': 'stop'}],
                **details,
                'usage': usage,
            },
        }
        frames = [event(choices=[{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}])]
        if details:
            frames.append(
                'event: progress\ndata: {"phase":"generation","status":"running","skill_execution":"running"}'
            )
        frames.extend(
            [
                event(choices=[{'index': 0, 'delta': {'content': text}, 'finish_reason': None}]),
                event(choices=[{'index': 0, 'delta': {}, 'finish_reason': 'stop'}], **details),
                event(choices=[], usage=usage),
                'data: [DONE]\n\n',
            ]
        )
        stream_examples[name] = {'summary': summary, 'value': '\n\n'.join(frames)}


def _agent_request_example(sample: str) -> str:
    sample = (
        '# 同一请求及续调复用 REQUEST_ID；新问题须生成新 UUID。\n'
        "REQUEST_ID=${REQUEST_ID:-$(python3 -c 'import uuid; print(uuid.uuid4())')}\n" + sample
    )
    return sample


def add_examples(document: dict[str, Any], routes: list[RouteContext]) -> None:
    for context in routes:
        route = context.original_route
        path_template = context.path_format
        if (
            not isinstance(route, APIRoute)
            or not route.include_in_schema
            or not path_template
            or not path_template.startswith(('/api/v1/', '/v1/'))
        ):
            continue
        key = (route.endpoint.__module__.rsplit('.', 1)[-1], route.endpoint.__name__)
        body = EXAMPLE_BODIES.get(key)
        if body is not None and (
            route.body_field is not None
            and isinstance(route.body_field.field_info.annotation, type)
            and issubclass(route.body_field.field_info.annotation, BaseModel)
        ):
            route.body_field.field_info.annotation.model_validate(body)
        for method in context.methods or set():
            operation = document['paths'][path_template][method.lower()]
            operation['summary'] = TITLES.get(key, operation['summary'])
            path = path_template
            for parameter in operation.get('parameters', []):
                if parameter['in'] == 'path':
                    name = parameter['name']
                    placeholder = 'REQUEST_ID' if name == 'client_request_id' and key[0] == 'agents' else name.upper()
                    path = path.replace('{' + name + '}', '${' + placeholder + '}')
            streaming = ' --no-buffer' if body and body.get('stream') is True else ''
            lines = [
                f'curl --fail-with-body{streaming} -X {method} "{{{{ORIGIN}}}}{path}"',
                '  -H "Authorization: Bearer $API_KEY"',
            ]
            parameters = operation.get('parameters', [])
            if key == ('agents', 'chat'):
                lines.append('  -H "Idempotency-Key: $REQUEST_ID"')
                _assistant_response_examples(operation)
            lines.extend(ASSISTANT_QUERY_ARGS.get(key[1], ()))
            if any(p['name'] == 'If-Match' for p in parameters):
                lines.append('  -H "If-Match: $ETAG"')
            if key in {('files', 'content'), ('skills', 'content'), ('knowledge', 'download')}:
                lines.append('  --output "${OUTPUT_PATH:-download.bin}"')
            if operation.get('x-transport-policy') == 'multipart_file':
                lines.extend(['  -F "file=@${FILE_PATH}"', '  -F "purpose=knowledge"'])
            elif body is not None:
                encoded = (
                    json.dumps(body, ensure_ascii=False, indent=2)
                    .replace(MODEL, '${EMBED_MODEL_ID}' if key == ('knowledge', 'create') else '${MODEL_ID}')
                    .replace(FILE, '${FILE_ID}')
                )
                lines.append('  -H "Content-Type: application/json"')
                lines.append('  --data @- <<JSON\n' + encoded + '\nJSON')
                content = operation.get('requestBody', {}).get('content', {}).get('application/json')
                if content is not None:
                    content['example'] = body
            sample = ' \\\n'.join(lines)
            sample = _agent_request_example(sample) if key == ('agents', 'chat') else sample
            operation['x-codeSamples'] = [{'lang': 'Shell', 'label': 'curl', 'source': sample}]
    # A filtered document only needs examples for its own real route group. Full coverage
    # is asserted by the route inventory test, rather than inventing placeholder routes.
