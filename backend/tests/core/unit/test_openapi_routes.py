import json

import pytest
from cryptography.fernet import Fernet
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

from daip.api.common.openapi import generate_schema
from daip.api.inference.responses import AgentCompletionResponse
from daip.api.main import create_app
from daip.bootstrap.settings import Settings

METHODS = {'get', 'post', 'put', 'patch', 'delete'}


def documented_operations(schema: dict) -> set[tuple[str, str]]:
    return {
        (method, path) for path, operations in schema['paths'].items() for method in operations if method in METHODS
    }


@pytest.fixture(scope='module')
def platform_app() -> FastAPI:
    return create_app(
        Settings(
            database_url='postgresql+asyncpg://test:test@127.0.0.1:1/test',
            redis_url='redis://127.0.0.1:1/0',
            credential_key=Fernet.generate_key().decode(),
        )
    )


def test_inference_explains_provider_limits_for_models_and_agents(platform_app: FastAPI) -> None:
    paths = generate_schema(platform_app, '/v1/')['paths']
    for path in (
        '/v1/chat/completions',
        '/v1/responses',
        '/v1/rerank',
        '/v1/embeddings',
        '/v1/agents/{agent_id}/chat/completions',
    ):
        responses = paths[path]['post']['responses']
        assert 'provider_rate_limited' in responses['429']['description']
        assert 'provider_insufficient_balance' in responses['502']['description']
        assert 'provider_quota_exhausted' in responses['502']['description']


def test_global_schema_uses_effective_paths_for_all_registered_operations(platform_app: FastAPI) -> None:
    expected = {
        (method.lower(), context.path_format)
        for context in iter_route_contexts(platform_app.routes)
        if isinstance(context.original_route, APIRoute) and context.original_route.include_in_schema
        for method in context.methods or set()
    }
    schema = platform_app.openapi()
    assert documented_operations(schema) == expected
    for resource in ('users', 'roles', 'departments'):
        assert f'/api/admin/{resource}' in schema['paths']
        assert f'/api/admin/{resource}/{{identifier}}' in schema['paths']
        assert f'/{resource}' not in schema['paths']
        assert f'/{resource}/{{identifier}}' not in schema['paths']


def test_regenerating_schema_preserves_registered_routes_and_operation_ids(platform_app: FastAPI) -> None:
    def original_paths() -> list[str]:
        return [
            context.original_route.path
            for context in iter_route_contexts(platform_app.routes)
            if isinstance(context.original_route, APIRoute)
        ]

    before = original_paths()
    first = platform_app.openapi()
    platform_app.openapi_schema = None
    second = platform_app.openapi()
    assert first == second
    assert original_paths() == before
    ids = [operation['operationId'] for operations in second['paths'].values() for operation in operations.values()]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize('prefix', ['/api/v1', '/v1'])
def test_grouped_schema_and_curl_samples_keep_nested_router_prefix(prefix: str) -> None:
    child = APIRouter()

    @child.get('/models')
    async def models() -> dict[str, str]:
        return {'status': 'ok'}

    parent = APIRouter(prefix=prefix)
    parent.include_router(child)
    app = FastAPI()
    app.include_router(parent)
    schema = generate_schema(app, prefix + '/')
    expected_path = prefix + '/models'
    assert documented_operations(schema) == {('get', expected_path)}
    assert '{{ORIGIN}}' + expected_path in schema['paths'][expected_path]['get']['x-codeSamples'][0]['source']


def test_all_resource_operations_use_one_standard_example_with_optional_request_key(platform_app: FastAPI) -> None:
    schema = platform_app.openapi()
    operations = [
        operation
        for path, methods in schema['paths'].items()
        if path.startswith('/api/v1/')
        for operation in methods.values()
        if any(param['name'] == 'Idempotency-Key' for param in operation.get('parameters', []))
    ]
    assert len(operations) == 12
    for operation in operations:
        parameter = next(param for param in operation['parameters'] if param['name'] == 'Idempotency-Key')
        assert parameter['required'] is False
        assert '省略' in parameter['description'] and '24' in parameter['description']
        samples = operation['x-codeSamples']
        assert len(samples) == 1
        assert samples[0]['lang'] == 'Shell' and samples[0]['label'] == 'curl'
        assert 'Idempotency-Key' not in samples[0]['source']
        assert 'REQUEST_ID' not in samples[0]['source']


def test_knowledge_download_documents_binary_file_with_original_media_type(platform_app: FastAPI) -> None:
    operation = platform_app.openapi()['paths']['/api/v1/knowledge-bases/{base_id}/documents/{document_id}/download'][
        'get'
    ]
    response = operation['responses']['200']
    assert response['content'] == {'*/*': {'schema': {'type': 'string', 'format': 'binary'}}}
    assert 'Content-Disposition' in response['headers']
    assert 'MIME' in operation['description'] or 'Content-Type' in operation['description']


def test_knowledge_agent_example_preserves_request_uuid_and_documents_continuation(platform_app: FastAPI) -> None:
    operation = platform_app.openapi()['paths']['/v1/agents/{agent_id}/chat/completions']['post']
    parameter = next(p for p in operation['parameters'] if p['name'] == 'Idempotency-Key')
    assert parameter['in'] == 'header' and parameter['required'] is False
    assert 'client_request_id' in parameter['description']
    assert 'polling_url' in operation['description'] and 'run.status=completed' in operation['description']
    assert '移除 Prefer: respond-async' in operation['description']
    assert any(p['name'] == 'Prefer' and p['in'] == 'header' for p in operation['parameters'])
    assert {'Location', 'Retry-After', 'Preference-Applied', 'X-Request-ID'} <= operation['responses']['202'][
        'headers'
    ].keys()
    assert '504' in operation['responses']
    assert '422' in operation['responses']
    assert '确认失败或取消后，新回合使用新 UUID' in operation['description']
    example = operation['x-codeSamples'][0]['source']
    assert 'REQUEST_ID=${REQUEST_ID:-' in example
    assert 'Idempotency-Key: $REQUEST_ID' in example
    assert 'uuid.uuid4()' in example
    assert '--no-buffer' in example
    assert '"include_progress": true' in example and '"include_usage": true' in example
    body = operation['requestBody']['content']['application/json']['example']
    assert body['stream'] is True and body['stream_options'] == {'include_progress': True, 'include_usage': True}


def test_agent_tool_results_and_download_examples(platform_app: FastAPI) -> None:
    schema = platform_app.openapi()
    paths = schema['paths']
    chat = paths['/v1/agents/{agent_id}/chat/completions']['post']
    assert 'get_current_time' in chat['description'] and 'run_skill_script' in chat['description']
    media = chat['responses']['200']['content']
    assert '缺少脚本执行权限' in chat['description'] and '已有登记成果文件' in chat['description']
    assert all('example' not in entry for entry in media.values())
    for name in ('report', 'no_script_permission'):
        data = media['application/json']['examples'][name]['value']
        reply = AgentCompletionResponse.model_validate(data)
        stream = media['text/event-stream']['examples'][name]['value']
        assert stream.endswith('data: [DONE]\n\n')
        frames = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith('data: {')]
        assert frames[-1]['usage']['total_tokens'] == reply.usage.total_tokens
        assert frames[-2]['choices'][0]['finish_reason'] == 'stop'
        if name == 'report':
            assert reply.output_files and reply.skill_execution == 'completed'
            assert frames[-2]['output_files'] == data['output_files']
        else:
            assert reply.choices[0].message.content
            for item in [data, *frames]:
                assert 'skill_execution' not in item and 'output_files' not in item
    endpoint = paths['/v1/agents/{agent_id}/requests/{client_request_id}/files/{file_id}/download']['get']
    assert endpoint['x-required-scopes'] == ['agents:invoke']
    assert 'application/octet-stream' in endpoint['responses']['200']['content']
    sample = endpoint['x-codeSamples'][0]['source']
    assert all(field in sample for field in ('REQUEST_ID', 'FILE_ID', 'END_USER', '--output'))


def test_model_inference_routes_document_gateway_timeout(platform_app: FastAPI) -> None:
    paths = platform_app.openapi()['paths']
    for path in ('/v1/chat/completions', '/v1/embeddings', '/v1/rerank'):
        responses = paths[path]['post']['responses']
        assert responses['504']['content']['application/json']['schema']['$ref'].endswith('/InferenceErrorEnvelope')


def test_public_agent_preparations_have_a_narrow_response_schema(platform_app: FastAPI) -> None:
    document = platform_app.openapi()
    paths = document['paths']
    schemas = document['components']['schemas']
    prefix = '/v1/agents/{agent_id}'
    preparation = prefix + '/preparations/{intent_id}'
    response = paths[prefix + '/chat/completions']['post']['responses']['202']
    assert response['content']['application/json']['schema']['$ref'].endswith('/AgentPreparationResponse')
    for operation in (paths[preparation]['get'], paths[preparation + '/cancel']['post']):
        model = operation['responses']['200']['content']['application/json']['schema']['$ref']
        assert model.endswith('/AgentPreparationStatus')
    fields = {'kind', 'id', 'status', 'phase', 'polling_url', 'run', 'error'}
    assert set(schemas['AgentPreparationResponse']['properties']) == fields | {'conversation_id'}
    assert set(schemas['AgentPreparationStatus']['properties']) == fields
    assert set(schemas['AgentPreparationRun']['properties']) == {'id', 'status', 'text', 'error'}


def test_agent_round_controls_and_stream_options_are_documented(platform_app: FastAPI) -> None:
    document = platform_app.openapi()
    prefix = '/v1/agents/{agent_id}/requests/{client_request_id}'
    for path, method in ((prefix, 'get'), (prefix + '/cancel', 'post')):
        operation = document['paths'][path][method]
        assert operation['x-required-scopes'] == ['agents:invoke']
        assert '400' in operation['responses'] and '422' not in operation['responses']
        if method == 'get':
            assert any(p['name'] == 'user' and p['required'] for p in operation['parameters'])
        else:
            assert operation['requestBody']['required']
        assert operation['responses']['200']['content']['application/json']['schema']['$ref'].endswith(
            '/AgentRequestStatus'
        )
        sample = operation['x-codeSamples'][0]['source']
        assert '${REQUEST_ID}' in sample
        assert ('--data-urlencode "user=$END_USER"' if method == 'get' else '"user": "customer-123"') in sample
    schemas = document['components']['schemas']
    assert set(schemas['AgentStreamOptions']['properties']) == {'include_progress', 'include_usage'}


def test_agent_history_examples_use_portable_query_encoding(platform_app: FastAPI) -> None:
    paths = platform_app.openapi()['paths']
    prefix = '/v1/agents/{agent_id}/conversations'
    for operation in (paths[prefix]['get'], *paths[prefix + '/{conversation_id}'].values()):
        sample = operation['x-codeSamples'][0]['source']
        assert '--get' in sample and '--url-query' not in sample
        assert '--data-urlencode "user=$END_USER"' in sample
        assert 'X-Request-ID' in operation['responses']['401']['headers']
    deletion = paths[prefix + '/{conversation_id}']['delete']['x-codeSamples'][0]['source']
    assert '-X DELETE' in deletion and '--data-urlencode "expected_version=$EXPECTED_VERSION"' in deletion


def test_mcp_schema_preserves_json_rpc_and_gateway_errors(platform_app: FastAPI) -> None:
    operation = platform_app.openapi()['paths']['/v1/mcp']['post']
    version = next(p for p in operation['parameters'] if p['name'] == 'MCP-Protocol-Version')
    assert version['in'] == 'header' and version['schema']['enum'] == ['2025-06-18', '2025-03-26']
    responses = operation['responses']
    result, rpc_error = responses['200']['content']['application/json']['schema']['oneOf']
    assert 'result' in result['required'] and 'error' in rpc_error['required']
    for status in ('400', '403'):
        types = responses[status]['content']['application/json']['schema']['oneOf']
        assert rpc_error in types
        assert {'$ref': '#/components/schemas/InferenceErrorEnvelope'} in types
    assert 'content' not in responses['202']


def test_delete_knowledge_library_explicitly_documents_reference_confirmation(platform_app: FastAPI) -> None:
    operation = platform_app.openapi()['paths']['/api/v1/knowledge-bases/{base_id}']['delete']
    parameter = next(p for p in operation['parameters'] if p['name'] == 'confirm_references')
    assert parameter['schema']['default'] is False
    assert 'knowledge_referenced' in parameter['description']
    assert 'confirm_references=true' in operation['description']
    assert 'confirm_references=true' not in operation['x-codeSamples'][0]['source']


def test_openapi_explains_agent_identity_pagination_and_background_results(platform_app: FastAPI) -> None:
    document = platform_app.openapi()
    schemas = document['components']['schemas']
    request = schemas['AgentPublicRequest']['properties']
    assert '/api/auth/me' in request['user']['description']
    assert '首次' in request['conversation_id']['description']
    assert '同一轮重试' in request['client_request_id']['description']
    assert '原密钥' in schemas['AgentPreparationStatus']['properties']['polling_url']['description']
    upload = document['paths']['/api/v1/files']['post']['requestBody']['content']['multipart/form-data']['schema']
    assert '原文件' in schemas[upload['$ref'].rsplit('/', 1)[-1]]['properties']['file']['description']
    operation = document['paths']['/api/v1/operations']['get']
    assert '下一页' in schemas['OperationPage']['properties']['next_cursor']['description']
    assert '身份凭据' in operation['responses']['401']['description']
