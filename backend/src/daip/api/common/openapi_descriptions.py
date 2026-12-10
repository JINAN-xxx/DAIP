"""Chinese descriptions for the public OpenAPI contracts and shared fields."""

import re
from http import HTTPStatus
from typing import Any

STATUS_DESCRIPTIONS = {
    200: '请求成功。',
    201: '资源已创建。',
    202: '请求已受理，可查询后续处理状态。',
    204: '操作成功，响应正文为空。',
    400: '请求体或字段无效。',
    401: '缺少有效的身份凭据。',
    403: '当前账号或密钥缺少所需权限。',
    404: '指定资源不存在或当前调用者无法访问。',
    409: '请求与资源当前状态或已有提交冲突。',
    412: '资源版本已更新，请读取最新 ETag 后再提交。',
    413: '请求体超过大小限制。',
    415: '请求的内容类型不受支持。',
    422: '请求字段、格式或业务约束校验失败。',
    428: '请求缺少 If-Match 版本条件。',
    429: '请求超过限流额度，请按 Retry-After 或稍后重试。',
    500: '服务处理请求时发生内部错误。',
    502: '上游服务调用失败或返回无效响应。',
    503: '所需服务暂时不可用。',
    504: '模型执行或等待结果超时。',
}

FIELD_DESCRIPTIONS = {
    'id': '当前对象的唯一标识。',
    'name': '对象的显示名称。',
    'description': '对象的用途或补充说明。',
    'object': '响应对象的类型标记。',
    'kind': '当前任务或响应的类别。',
    'status': '当前处理状态，取值见字段枚举。',
    'phase': '当前处理阶段。',
    'progress': '各处理阶段的进度计数。',
    'result': '处理完成后的结果，返回内容随任务类型变化。',
    'error': '失败时返回的错误详情。无错误时为 null，JSON-RPC 对应字段可省略。',
    'code': '供客户端识别错误原因的错误码。',
    'message': '可供用户阅读的错误说明。',
    'details': '可选的错误详情，结构随错误码变化。',
    'request_id': '服务端请求 ID，对应 X-Request-ID，可用于排查请求。',
    'type': '推理错误的类别。',
    'param': '与错误相关的请求字段，无关联字段时为 null。',
    'created_at': '创建时间，采用带时区的 ISO 8601 格式。',
    'updated_at': '最后更新时间，采用带时区的 ISO 8601 格式。',
    'expires_at': '失效时间，为 null 时表示无已设置的失效时间。',
    'deleted_at': '进入回收或删除状态的时间。',
    'retention_until': '回收文件的保留截止时间。',
    'version': '当前资源的版本，用于并发更新校验。',
    'acl_version': '当前访问控制规则的版本。',
    'resource_version': '资源状态版本，与技能包版本相互独立。',
    'current_revision_id': '当前生效的不可变修订 ID。',
    'active_revision': '当前生效的索引版本 ID。',
    'active_job_id': '当前在处理中的关联任务 ID。',
    'owner_id': '资源所有者的账号 ID。',
    'owner_name': '资源所有者的展示名称。',
    'uploader_id': '原文件上传者的账号 ID。',
    'base_id': '知识库 ID，从知识库列表或创建结果取得。',
    'folder_id': '目标目录 ID，为 null 时使用知识库根目录。',
    'parent_id': '上级目录 ID，为 null 时位于根目录。',
    'document_id': '知识库文档 ID，从文档列表取得。',
    'file_id': '平台文件 ID，从文件上传或文件列表结果取得。',
    'file_ids': '需要入库的原文件 ID 列表，使用上传结果中的 id。',
    'source_file_id': '派生文件对应的原始文件 ID。',
    'file_name': '文档关联的文件名。',
    'original_filename': '上传时的文件名。',
    'display_name': '当前对用户展示的文件或账号名称。',
    'file_size': '文档所关联原文件的大小，单位为字节。',
    'size': '文件大小，单位为字节。',
    'mime': '文件的 MIME 类型。',
    'sha256': '原文件内容的 SHA-256 校验值。',
    'purpose': '文件用途，例如 knowledge 或 skill。',
    'file': '待上传的原文件，使用 multipart/form-data 传入二进制内容。',
    'reference_count': '平台中仍引用该文件的次数。',
    'storage_status': '文件在对象存储中的核验状态。',
    'acl_entry_count': '文件当前访问授权条目的数量。',
    'acl_nearest_expire_at': '当前访问授权中最近的到期时间。',
    'uploader_access_enabled': '上传者是否拥有该文件的读取权限。',
    'access': '当前资源的访问范围。',
    'parser_version': '派生内容使用的解析器版本。',
    'parsing_engine': '文档实际使用的解析引擎。',
    'embed_model_id': '向量模型 ID。创建时省略则使用平台默认向量模型。',
    'rerank_model_id': '该知识库显式选择的重排模型 ID。',
    'use_default_rerank': '是否继承平台默认重排模型。',
    'chunk_size': '文档切片的目标长度。',
    'chunk_overlap': '相邻切片的重叠长度，应小于切片目标长度。',
    'chunk_count': '当前文档的切片数量。',
    'document_count': '当前知识库的文档数量。',
    'index_status': '知识库索引的处理状态。',
    'document_policy': '知识库文档采用的权限规则。',
    'sharing_scope': '知识库当前共享范围。',
    'availability': '当前账号能否使用此知识库。',
    'can_manage': '当前登录账号是否具备资源管理权。',
    'enable_knowledge_graph': '是否已启用知识图谱。',
    'llm_model_id': '知识图谱构建使用的对话模型 ID。',
    'graph_status': '知识图谱的处理状态。',
    'graph_error': '知识图谱相关操作的错误详情。',
    'last_error': '最近一次处理失败的错误详情。',
    'job_id': '当前文档关联的索引任务 ID。',
    'query': '本次查询的文本。',
    'top_k': '本次检索最多返回的匹配片段数。',
    'similarity_threshold': '检索候选的相似度下限。',
    'draft_id': '技能预检返回的草稿 ID，用于确认导入。',
    'skill_id': '技能 ID，从技能列表或导入结果取得。',
    'revision_id': '技能修订 ID，从修订列表取得。',
    'slug': '技能包中的稳定标识。',
    'package_version': '技能包声明的版本标签。',
    'content_hash': '技能解析内容的校验值。',
    'package_sha': '技能原始包的 SHA-256 校验值。',
    'file_count': '该技能包内的文件数。',
    'total_bytes': '技能包内所有文件的大小合计，单位为字节。',
    'action': '预检判断的导入动作，例如安装、更新或恢复。',
    'target_skill_id': '本次导入将更新或恢复的已有技能 ID。',
    'current_package_version': '目标技能目前的包版本。',
    'filename': '原始包的文件名。',
    'expected_version': '调用方读取到的资源版本，用于并发校验。',
    'native_id': '任务对应的原生操作记录 ID。',
    'operation_id': '异步操作 ID，从受理回执或 Location 地址取得。',
    'items': '当前页的结果列表。',
    'next_cursor': '下一页游标。为 null 时已到最后一页。',
    'has_more': '是否还有下一页数据。',
    'limit': '每页最多返回的数量。',
    'cursor': '上一页响应的 next_cursor。首次请求可省略。',
    'agent_id': '智能体 ID，可从「我的助手」的 API 调用地址中取得。',
    'intent_id': '知识准备任务 ID，从异步受理回执取得。',
    'conversation_id': '会话 ID，从发送消息的响应或会话列表取得。',
    'client_request_id': '本轮请求的 UUID。重试同一轮时沿用原值。',
    'user': '终端用户的稳定标识。正式接入时由调用方后端从已认证的业务会话取得。',
    'run': '已创建的主回答运行，尚处于知识准备阶段时为 null。',
    'conversation': '当前会话的基本信息。',
    'turns': '本页的用户提问及智能体回复，按回合顺序返回。',
    'next_before': '下一页更早回合的游标，作为详情接口的 before 参数。',
    'sequence': '回合在会话中的顺序编号。',
    'title': '会话标题。',
    'user_message': '用户在这一轮提交的消息。',
    'assistant_message': '智能体在这一轮生成的回复。',
    'preparation_id': '当前会话关联的知识准备任务 ID。',
    'polling_url': '查看异步知识准备状态的地址，使用发起请求的原密钥。',
    'welcome_message': '智能体的展示欢迎语。',
    'memory_available': '此会话当前是否可以继续使用会话记忆。',
    'summary_used': '当前会话记忆是否已使用历史摘要。',
    'plaza': '此会话是否从助手广场创建。',
    'model': '要调用或本次实际使用的平台模型 ID。',
    'messages': '按发送顺序排列的消息数组。',
    'role': '消息发送方，例如 user 或 assistant。',
    'content': '消息的文本正文。',
    'stream': '为 true 时使用 SSE 流式返回，为 false 时返回完整 JSON。',
    'temperature': '采样温度，数值越高，生成通常越多样。',
    'top_p': '累积概率采样阈值。',
    'max_tokens': '本次最多生成的输出 Token 数。',
    'presence_penalty': '出现惩罚，用于影响模型是否引入新的内容。',
    'frequency_penalty': '频率惩罚，用于降低高频重复。',
    'stop': '触发停止的文本序列，可以传单个字符串或字符串数组。',
    'input': '待向量化的文本，可传单条字符串或字符串数组。',
    'encoding_format': '向量返回格式。float 为浮点数组，base64 为小端 Float32 的 Base64 字符串。',
    'dimensions': '指定输出向量维度，需由所选模型支持。',
    'documents': '参与重排的候选文档列表。',
    'top_n': '重排后最多返回的候选数量。',
    'return_documents': '是否同时返回候选文档正文。',
    'text': '返回的文本内容。',
    'index': '该条结果在所属数组或原输入中的序号。',
    'usage': '本次请求由上游确认的 Token 用量。',
    'billed_units': '供应商报告的计费单元。',
    'tokens': '供应商报告的输入和输出 Token 数。',
    'search_units': '供应商确认的检索计量单元数，未确认时为 null。',
    'input_tokens': '供应商确认的输入 Token 数，未确认时为 null。',
    'output_tokens': '供应商确认的输出 Token 数，未确认时为 null。',
    'jsonrpc': 'JSON-RPC 协议版本，固定为 2.0。',
    'username': '用于登录的账号。',
    'password': '账号密码。',
    'is_admin': '当前账号是否为超级管理员。',
    'permissions': '当前账号生效的功能权限代码。',
}

SCHEMA_DESCRIPTIONS = {
    'AgentPublicRequest': {
        'user': '终端用户的稳定标识，由接入方后端从已认证的业务会话取得。使用 DAIP 登录时可取 /api/auth/me 返回的 id。测试时可使用自定义字符串。',
        'message': '本轮的新消息。续聊时发送本轮内容，平台会加载会话上下文。',
        'client_request_id': '每个新回合生成一个 UUID。也可在 Idempotency-Key 请求头中提供，同一轮重试应复用原值。',
        'conversation_id': '首次发消息时省略，服务端会新建会话。续聊时填写上一轮返回的会话 ID，并使用相同的 user。',
    },
    'UserResponse': {'id': '当前 DAIP 账号的 UUID，可作为智能体接口的 user。'},
    'CompletionChoice': {'message': '这一条候选回复的角色、正文和可选推理文本。'},
    'ChatBody': {
        'user': '可选的调用方用户标识，用于关联调用。',
        'n': '候选回复数量，支持 1。',
        'metadata': '接受客户端提供的字符串键值对。',
    },
    'ResponseBody': {
        'instructions': '当前请求的开发者指令。',
        'stream': '为 true 时返回 Responses 命名事件。',
        'store': '使用 false 或省略。多轮调用通过 input 回传历史。',
        'background': '使用 false 或省略。响应在当前请求内返回。',
        'previous_response_id': '省略。续聊时在 input 中提供历史消息和工具结果。',
        'tools': '客户端可执行的函数清单。每项使用扁平格式，包含 type、name 和 parameters。',
        'tool_choice': '选择自动调用、禁用、必须调用或指定函数。',
        'text': '通过 format 指定文本、JSON 对象或 JSON Schema 输出。',
        'max_output_tokens': '本轮输出上限，实际值以模型配置为上限。',
        'metadata': '由客户端提供，并在响应中返回。',
    },
    'OperationInfo': {'result': '当前任务的结果。知识检索成功后可在其中读取命中片段。'},
}

OPERATION_DESCRIPTIONS = {
    ('get', '/v1/models'): '列出当前密钥获准调用的模型。发送模型请求时使用列表中的 id。',
    ('get', '/v1/models/{model_id}'): '查询当前密钥授权且可调用的指定模型。',
    ('post', '/v1/embeddings'): '将单条或批量文本、Token ID 序列转换为向量，支持 float 和 base64。',
    ('post', '/v1/rerank'): '按相关性分数降序返回最多 top_n 条候选，同分时按原候选序号排序。',
    (
        'get',
        '/api/v1/knowledge-bases/{base_id}/folders/{folder_id}',
    ): '读取指定文件夹及其当前版本 ETag，可使用创建响应中的 Location 地址。',
    ('get', '/v1/agents/{agent_id}/conversations'): '列出指定 user 的对话，可用最后一个会话 ID 继续分页。',
    (
        'get',
        '/v1/agents/{agent_id}/conversations/{conversation_id}',
    ): '读取指定会话的历史问答，可用 next_before 继续读取更早回合。',
    (
        'delete',
        '/v1/agents/{agent_id}/conversations/{conversation_id}',
    ): '删除指定会话。先读取会话详情取得当前 version。',
    ('get', '/v1/agents/{agent_id}/preparations/{intent_id}'): '查询异步知识准备状态，使用初次提交返回的 polling_url。',
    ('post', '/v1/agents/{agent_id}/preparations/{intent_id}/cancel'): '请求停止异步知识准备，可继续查询确认最终状态。',
    (
        'get',
        '/api/v1/knowledge-bases/{base_id}/documents/{document_id}/preview',
    ): '提取文档正文以供预览，并返回解析器版本和文档切片数量。',
    ('post', '/api/auth/login'): '使用 DAIP 账号和密码登录。响应中的 user.id 是当前账号 UUID。',
    ('get', '/api/auth/me'): '使用登录 Cookie 查询当前账号。响应中的 id 可作为 DAIP 用户在智能体接口中的 user。',
}

BEFORE_DESCRIPTIONS = {
    '/v1/agents/{agent_id}/conversations': '上一页最后一条会话的 ID。首次请求可省略。',
    '/v1/agents/{agent_id}/conversations/{conversation_id}': '详情响应的 next_before，用于读取更早的回合。首次请求可省略。',
}

CHINESE = re.compile(r'[\u3400-\u9fff]')
HTTP_PHRASES = {status.phrase for status in HTTPStatus} | {'Successful Response', 'Validation Error'}


def describe_public_documentation(document: dict[str, Any]) -> None:
    schemas = document['components']['schemas']
    visited: set[str] = set()

    def describe_schema(schema: dict[str, Any], name: str = '') -> None:
        if reference := schema.get('$ref'):
            target = reference.rsplit('/', 1)[-1]
            if target in schemas and target not in visited:
                visited.add(target)
                describe_schema(schemas[target], target)
        overrides = SCHEMA_DESCRIPTIONS.get(name, {})
        for key, field in schema.get('properties', {}).items():
            description = overrides.get(key) or FIELD_DESCRIPTIONS.get(key)
            if description and not CHINESE.search(field.get('description', '')):
                field['description'] = description
            describe_schema(field)
        for key in ('anyOf', 'oneOf', 'allOf'):
            for option in schema.get(key, []):
                describe_schema(option)
        if isinstance(items := schema.get('items'), dict):
            describe_schema(items)

    for path, methods in document['paths'].items():
        if not path.startswith(('/api/v1/', '/v1/')) and path not in {'/api/auth/login', '/api/auth/me'}:
            continue
        for method, operation in methods.items():
            if method not in {'get', 'post', 'put', 'patch', 'delete'}:
                continue
            if description := OPERATION_DESCRIPTIONS.get((method, path)):
                operation.setdefault('description', description)
            for parameter in operation.get('parameters', []):
                name = parameter['name']
                description = BEFORE_DESCRIPTIONS.get(path) if name == 'before' else FIELD_DESCRIPTIONS.get(name)
                if description and not CHINESE.search(parameter.get('description', '')):
                    parameter['description'] = description
            content = operation.get('requestBody', {}).get('content', {})
            for media in content.values():
                describe_schema(media.get('schema', {}))
            for status, response in operation['responses'].items():
                if (
                    response.get('description') in HTTP_PHRASES
                    and status.isdecimal()
                    and (translation := STATUS_DESCRIPTIONS.get(int(status)))
                ):
                    response['description'] = translation
                for media in response.get('content', {}).values():
                    describe_schema(media.get('schema', {}))
