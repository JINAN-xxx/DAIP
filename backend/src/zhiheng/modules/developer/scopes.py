"""Finite, issuance-time capabilities; model allowlists are an additional restriction."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Literal

from zhiheng.shared.errors import AppError
from zhiheng.shared.platform_permissions import require_capability
from zhiheng.shared.principal import Principal

Scope = Literal[
    'models:invoke',
    'agents:invoke',
    'agents:history_read',
    'agents:history_delete',
    'mcp:invoke',
    'files:read',
    'files:write',
    'knowledge:read',
    'knowledge:write',
    'knowledge:query',
    'skills:read',
    'skills:write',
]


@dataclass(frozen=True)
class ScopeDefinition:
    scope: Scope
    label: str
    description: str
    requires_models: bool = False


SCOPE_DEFINITIONS = (
    ScopeDefinition('models:invoke', '模型调用', '调用允许列表中的模型', True),
    ScopeDefinition('agents:invoke', '智能体调用', '调用此密钥选定的智能体'),
    ScopeDefinition(
        'agents:history_read', '读取智能体 API 会话', '列出或读取所选智能体的 API 会话，需同时勾选智能体调用'
    ),
    ScopeDefinition('agents:history_delete', '删除智能体 API 会话', '删除所选智能体的 API 会话，需同时勾选智能体调用'),
    ScopeDefinition('mcp:invoke', 'MCP 工具调用', '调用此密钥选定的已发布工具'),
    ScopeDefinition('files:read', '读取文件', '读取已授权文件的元数据与内容'),
    ScopeDefinition('files:write', '管理文件', '上传、回收与恢复已授权文件'),
    ScopeDefinition('knowledge:read', '读取知识库', '读取已授权知识库、目录与文档元数据'),
    ScopeDefinition('knowledge:write', '管理知识库', '按授权创建知识库、入库、重建或删除'),
    ScopeDefinition('knowledge:query', '知识检索', '检索已授权知识库中的片段'),
    ScopeDefinition('skills:read', '读取技能', '读取已授权个人技能与不可变修订'),
    ScopeDefinition('skills:write', '管理技能', '预检、确认、启停与删除个人技能'),
)
SCOPES: tuple[Scope, ...] = tuple(item.scope for item in SCOPE_DEFINITIONS)
INVOKE_SCOPES: tuple[Scope, ...] = ('models:invoke', 'agents:invoke')
RESOURCE_RPM_MAX = 120
ResourceKind = Literal['file', 'knowledge_base', 'skill']
ResourceAction = Literal['read', 'write', 'query', 'delete']


def resource_scope(kind: ResourceKind, action: ResourceAction) -> Scope:
    if kind == 'file':
        return 'files:read' if action == 'read' else 'files:write'
    if kind == 'skill':
        return 'skills:read' if action == 'read' else 'skills:write'
    if action == 'query':
        return 'knowledge:query'
    return 'knowledge:read' if action == 'read' else 'knowledge:write'


def validate_actions(kind: ResourceKind, actions: tuple[ResourceAction, ...]) -> None:
    if not actions or len(set(actions)) != len(actions) or (kind != 'knowledge_base' and 'query' in actions):
        raise ValueError('Invalid resource actions')


def require_creation_capability(principal: Principal, kind: ResourceKind) -> None:
    if kind == 'knowledge_base':
        require_capability(principal, 'knowledge', 'create')
    elif kind == 'skill':
        require_capability(principal, 'skills', 'create')


def require_key_capabilities(principal: Principal, scopes: Sequence[str] = (), *, operation: str = 'invoke') -> None:
    """The same functional gate applies to catalog projection, issuance and use."""
    require_capability(principal, 'developer', operation)
    for scope in scopes:
        namespace, action = scope.split(':')
        if namespace not in {'knowledge', 'skills', 'agents', 'mcp'}:
            continue
        if action == 'write':
            operations = (
                ('create', 'update', 'delete', 'import', 'rebuild')
                if namespace == 'knowledge'
                else ('create', 'update', 'delete', 'toggle')
            )
            principal.require_any_permission(*(f'platform:{namespace}:{item}' for item in operations))
        else:
            capability = {'invoke': 'use', 'history_read': 'read', 'history_delete': 'conversation_delete'}.get(
                action, action
            )
            require_capability(principal, namespace, capability)


def scope_catalog(principal: Principal) -> dict[str, object]:
    definitions: list[dict[str, object]] = []
    for item in SCOPE_DEFINITIONS:
        reason = None
        try:
            require_key_capabilities(principal, (item.scope,), operation='key_create')
        except AppError:
            reason = f'当前账号没有签发“{item.label}”的权限'
        definitions.append({**asdict(item), 'grantable': reason is None, 'reason': reason})
    create_kinds: list[ResourceKind] = []
    for kind in ('file', 'knowledge_base', 'skill'):
        try:
            require_key_capabilities(principal, (resource_scope(kind, 'write'),), operation='key_create')
            require_creation_capability(principal, kind)
        except AppError:
            continue
        create_kinds.append(kind)
    return {
        'scopes': SCOPES,
        'definitions': definitions,
        'create_resource_kinds': create_kinds,
        'caps': {'resource_rpm_min': 1, 'resource_rpm_max': RESOURCE_RPM_MAX},
    }
