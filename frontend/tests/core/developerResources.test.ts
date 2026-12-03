import assert from 'node:assert/strict'
import test from 'node:test'
import * as api from '../../src/modules/developer/api/index.ts'
import * as docs from '../../src/modules/developer/apiDocs.ts'

const capabilities = {
  scopes: ['files:read', 'models:invoke'],
  definitions: [
    {
      scope: 'files:read',
      label: '文件',
      description: '读取',
      requires_models: false,
      grantable: true,
      reason: null
    },
    {
      scope: 'models:invoke',
      label: '模型',
      description: '推理',
      requires_models: true,
      grantable: true,
      reason: null
    }
  ],
  caps: { resource_rpm_min: 1, resource_rpm_max: 120 }
}
void test('catalog drives conditional model requirements and rejects empty or unknown scopes', () => {
  assert.equal(typeof api.parseScopeCatalog, 'function')
  const catalog = api.parseScopeCatalog(capabilities)
  assert.match(api.keySelectionError(['files:read'], [], catalog), /授权对象/)
  assert.equal(
    api.keySelectionError(
      ['files:read'],
      [],
      catalog,
      [],
      [{ kind: 'file', resource_id: 'file', actions: ['read'] }]
    ),
    ''
  )
  assert.match(api.keySelectionError(['models:invoke'], [], catalog), /模型/)
  assert.match(api.keySelectionError([], [], catalog), /能力/)
  assert.match(api.keySelectionError(['files:root'], [], catalog), /能力/)
  assert.throws(() => api.parseScopeCatalog({ ...capabilities, definitions: [] }))
})
void test('key and application decoders preserve resource fields, budgets, limits and dates', () => {
  assert.equal(typeof api.parseKey, 'function')
  const key = api.parseKey({
    id: 'key',
    name: 'Resource',
    application_id: 'app',
    prefix: 'sk-zh-masked',
    status: 'active',
    model_ids: [],
    agent_ids: [],
    resource_grants: [{ kind: 'file', resource_id: 'f', actions: ['read'] }],
    create_resource_kinds: [],
    scopes: ['files:read'],
    resource_rpm_limit: 7,
    rpm_limit: 2,
    tpm_limit: 100,
    concurrency_limit: 3,
    monthly_points_limit: '1.25',
    expires_at: 'tomorrow',
    last_used_at: null
  })
  assert.deepEqual(key.scopes, ['files:read'])
  assert.equal(key.resourceRpmLimit, 7)
  assert.deepEqual(key.resourceGrants, [{ kind: 'file', resource_id: 'f', actions: ['read'] }])
  assert.equal(key.monthlyPointsLimit, '1.25')
  const app = api.parseApplication({
    id: 'app',
    owner_id: 'owner',
    code: 'old',
    name: 'Original',
    status: 'active',
    version: 2,
    created_at: 'created',
    updated_at: 'updated',
    source_file_limit: 1000,
    source_byte_limit: 1073741824
  })
  const changed = api.applyResourceVersion(app, 8, { sourceFileLimit: 10, sourceByteLimit: 20 })
  assert.deepEqual(changed, { ...app, version: 8, sourceFileLimit: 10, sourceByteLimit: 20 })
  assert.equal(app.version, 2)
  const refreshed = {
    ...app,
    applicationName: 'Renamed remotely',
    status: 'disabled' as const,
    updatedAt: 'new time'
  }
  const current = api.applyResourceVersion(app, 9, undefined, refreshed)
  assert.equal(current.applicationName, 'Renamed remotely')
  assert.equal(current.status, 'disabled')
  assert.equal(current.applicationId, app.applicationId)
  assert.equal(current.ownerId, app.ownerId)
  assert.equal('applicationCode' in current, false)
})
void test('candidate actions remain the server delegated intersection and invalid bindings stay opaque', () => {
  assert.equal(typeof api.parseResourceCandidate, 'function')
  const shared = api.parseResourceCandidate({
    kind: 'knowledge_base',
    resource_id: 'kb',
    display_name: 'Shared',
    status: 'empty',
    owned: false,
    allowed_actions: ['read', 'query']
  })
  assert.deepEqual(shared.allowedActions, ['read', 'query'])
  const snapshot = api.parseResourceAccess({
    application_version: 4,
    source_count: 1,
    source_bytes: 5,
    source_file_limit: 1000,
    source_byte_limit: 1073741824,
    can_bind_resources: true,
    can_configure_quota: false,
    items: [
      {
        kind: 'file',
        resource_id: 'gone',
        display_name: '资源已失效',
        status: 'unavailable',
        owned: false,
        allowed_actions: [],
        actions: ['read'],
        available: false
      }
    ]
  })
  assert.equal(snapshot.items[0]?.displayName, '资源已失效')
  assert.equal(snapshot.sourceCount, 1)
  assert.equal(snapshot.canConfigureQuota, false)
})
void test('documentation renders every actual operation and resolves DTO fields and shared curl metadata', () => {
  assert.equal(typeof docs.parseOpenApiDocuments, 'function')
  const result = docs.parseOpenApiDocuments({
    openapi: '3.1.0',
    paths: {
      '/api/v1/skills': {
        get: {
          operationId: 'skills',
          summary: '技能列表',
          'x-required-scopes': ['skills:read'],
          responses: { '200': { description: 'OK' } },
          'x-codeSamples': [
            { lang: 'Shell', label: 'curl', source: 'curl {{ORIGIN}}/api/v1/skills' }
          ]
        }
      },
      '/api/v1/knowledge-bases': {
        post: {
          operationId: 'bases',
          summary: '创建知识库',
          requestBody: {
            content: { 'application/json': { schema: { $ref: '#/components/schemas/Create' } } }
          },
          responses: {
            '200': {
              description: '请求成功',
              content: {
                'application/json': {
                  schema: {
                    type: 'array',
                    items: { $ref: '#/components/schemas/Create' }
                  }
                }
              }
            },
            '202': {
              description: '请求已受理',
              content: {
                'application/json': { schema: { $ref: '#/components/schemas/Operation' } }
              }
            }
          },
          'x-codeSamples': [{ lang: 'Shell', label: 'curl', source: 'curl create knowledge' }]
        }
      }
    },
    components: {
      schemas: {
        Create: {
          type: 'object',
          required: ['name'],
          properties: {
            name: { type: 'string', maxLength: 100, description: '知识库名称' },
            options: { $ref: '#/components/schemas/Operation' }
          }
        },
        Operation: {
          type: 'object',
          properties: { status: { type: 'string', description: '当前任务状态' } }
        }
      }
    }
  })
  assert.equal(result.length, 2)
  assert.equal(result[1]?.fields?.[0]?.name, 'name')
  assert.equal(result[1]?.fields?.[0]?.required, true)
  assert.equal(result[1]?.fields[0]?.type, '字符串')
  assert.match(result[1]?.fields[0]?.description ?? '', /知识库名称。最长长度 100/)
  assert.ok(result[1]?.fields.some((field) => field.name === 'options.status'))
  assert.deepEqual(
    result[1]?.responseFields.map((response) => [response.status, response.fields[0]?.name]),
    [
      ['200', '[].name'],
      ['202', 'status']
    ]
  )
  assert.equal(result[0]?.curlExample, 'curl {{ORIGIN}}/api/v1/skills')
})

void test('documentation requires one authoritative curl sample and never invents a fallback', () => {
  for (const samples of [
    undefined,
    [],
    [
      { lang: 'Shell', label: 'curl', source: 'curl basic' },
      { lang: 'Shell', label: 'curl · 可靠重试', source: 'curl retry' }
    ],
    [{ lang: 'Shell', label: 'curl', source: '' }],
    [{ lang: 'Python', label: 'python', source: 'print(1)' }]
  ]) {
    assert.throws(() =>
      docs.parseOpenApiDocuments({
        openapi: '3.1.0',
        paths: {
          '/api/v1/files': {
            post: {
              operationId: 'upload',
              responses: { '201': { description: 'Created' } },
              ...(samples === undefined ? {} : { 'x-codeSamples': samples })
            }
          }
        }
      })
    )
  }
})

void test('server denies scope issuance without hiding read-only scope definitions', () => {
  const catalog = api.parseScopeCatalog({
    ...capabilities,
    definitions: capabilities.definitions.map((item) => ({
      ...item,
      grantable: item.scope !== 'files:read',
      reason: item.scope === 'files:read' ? '权限已撤销' : null
    }))
  })
  assert.equal(catalog.definitions[0]?.grantable, false)
  assert.equal(catalog.definitions[0]?.reason, '权限已撤销')
  assert.match(api.keySelectionError(['files:read'], [], catalog), /权限/)
  assert.throws(() =>
    api.parseScopeCatalog({
      ...capabilities,
      definitions: [
        { ...capabilities.definitions[0], grantable: undefined },
        capabilities.definitions[1]
      ]
    })
  )
})
