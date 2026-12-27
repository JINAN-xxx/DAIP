import { copyText as copyClipboardText } from '../../shared/clipboard.ts'
import { list, object, string } from '../../shared/validation.ts'

export interface ApiField {
  name: string
  type: string
  required?: boolean
  description: string
}
export interface ApiDocument {
  id: string
  method: string
  path: string
  title: string
  description: string
  scopes: string[]
  scopeMode: string
  fields: ApiField[]
  responseFields: { status: string; fields: ApiField[] }[]
  curlExample: string
  requestExample: string
  responseExamples: { status: string; format: string; summary: string; text: string }[]
  responses: string
}
const typeLabels: Record<string, string> = {
  string: '字符串',
  integer: '整数',
  number: '数字',
  boolean: '布尔值',
  object: '对象',
  array: '数组',
  null: '空值'
}
const parameterLocations: Record<string, string> = {
  path: '路径',
  query: '查询参数',
  header: '请求头',
  cookie: 'Cookie'
}
const constraintLabels: Record<string, string> = {
  minimum: '最小值',
  maximum: '最大值',
  exclusiveMinimum: '必须大于',
  minLength: '最短长度',
  maxLength: '最长长度',
  minItems: '最少项数',
  maxItems: '最多项数',
  default: '默认值',
  enum: '可选值',
  const: '固定值'
}
function alternatives(schema: Record<string, unknown>): Record<string, unknown>[] {
  return [schema.anyOf, schema.oneOf, schema.allOf].flatMap((option) =>
    Array.isArray(option) ? option.map(object) : []
  )
}
function schemaType(schema: Record<string, unknown>): string {
  const options = alternatives(schema)
  if (options.length) return [...new Set(options.map(schemaType))].join(' / ')
  if (schema.format === 'binary') return '二进制文件'
  if (schema.format === 'uuid') return 'UUID'
  if (schema.format === 'date-time') return '日期时间'
  if (schema.const !== undefined && schema.type === undefined)
    return typeLabels[typeof schema.const] ?? '对象'
  if (schema.type === 'array' && schema.items) return `数组（${schemaType(object(schema.items))}）`
  return typeLabels[String(schema.type)] ?? '对象'
}
function describeField(schema: Record<string, unknown>): string {
  const limits = Object.entries(constraintLabels)
    .filter(([key]) => schema[key] !== undefined)
    .map(([key, label]) => `${label} ${JSON.stringify(schema[key])}`)
  const description =
    typeof schema.description === 'string' ? schema.description.replace(/。$/, '') : ''
  return [description, ...limits].filter(Boolean).join('。')
}
export function parseOpenApiDocuments(value: unknown): ApiDocument[] {
  const document = object(value)
  if (document.openapi !== '3.1.0') throw new Error('接口规范版本不正确')
  const paths = object(document.paths)
  const components = document.components ? object(document.components) : {}
  const schemas = components.schemas ? object(components.schemas) : {}
  function resolve(value: unknown): Record<string, unknown> {
    const schema = object(value)
    return typeof schema.$ref === 'string'
      ? object(schemas[schema.$ref.split('/').at(-1) ?? ''])
      : schema
  }
  function fields(value: unknown, parent = '', ancestors: readonly string[] = []): ApiField[] {
    if (!value) return []
    const reference = object(value).$ref
    if (typeof reference === 'string' && ancestors.includes(reference)) return []
    const nextAncestors = typeof reference === 'string' ? [...ancestors, reference] : ancestors
    const schema = resolve(value)
    if (schema.type === 'array') return fields(schema.items, `${parent}[]`, nextAncestors)
    const options = alternatives(schema)
    if (options.length) {
      const rows = new Map<string, ApiField>()
      for (const option of options)
        for (const field of fields(option, parent, nextAncestors)) rows.set(field.name, field)
      return [...rows.values()]
    }
    const required = Array.isArray(schema.required) ? schema.required : []
    return Object.entries(schema.properties ? object(schema.properties) : {}).flatMap(
      ([key, value]) => {
        const property = object(value)
        const name = parent ? `${parent}.${key}` : key
        return [
          {
            name,
            type: schemaType(property),
            required: required.includes(key),
            description: describeField(property)
          },
          ...fields(property, name, nextAncestors)
        ]
      }
    )
  }
  const result: ApiDocument[] = []
  for (const [path, methods] of Object.entries(paths))
    for (const [method, value] of Object.entries(object(methods))) {
      if (!['get', 'post', 'put', 'patch', 'delete'].includes(method)) continue
      const operation = object(value),
        responses = object(operation.responses)
      const request = operation.requestBody ? object(operation.requestBody) : {}
      const content = request.content ? object(request.content) : {}
      const media = Object.values(content)[0],
        body = media ? object(media) : {}
      const responseExamples = Object.entries(responses).flatMap(([status, value]) => {
        const response = object(value)
        if (!response.content) return []
        return Object.entries(object(response.content)).flatMap(([format, media]) => {
          const { example, examples } = object(media)
          const entries = examples
            ? Object.entries(object(examples)).map(([name, item]) => {
                const { summary, value } = object(item)
                return { summary: typeof summary === 'string' ? summary : name, value }
              })
            : [{ summary: '', value: example }]
          return entries.flatMap(({ summary, value }) => {
            if (value === undefined) return []
            const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2)
            return [{ status, format, summary, text }]
          })
        })
      })
      const responseFields = Object.entries(responses)
        .filter(([status]) => status.startsWith('2'))
        .map(([status, value]) => {
          const response = object(value)
          const content = response.content ? object(response.content) : {}
          const media = content['application/json']
          return { status, fields: media ? fields(object(media).schema) : [] }
        })
        .filter((response) => response.fields.length)
      const parameters = operation.parameters
        ? list(object)(operation.parameters).map((item) => ({
            name: string(item.name),
            type: `${parameterLocations[String(item.in)] ?? '参数'} · ${schemaType(object(item.schema))}`,
            required: item.required === true,
            description: describeField({ ...object(item.schema), description: item.description })
          }))
        : []
      const samples = list(object)(operation['x-codeSamples'])
      const sample = samples[0]
      if (
        samples.length !== 1 ||
        !sample ||
        sample.lang !== 'Shell' ||
        sample.label !== 'curl' ||
        typeof sample.source !== 'string' ||
        !sample.source.trim()
      )
        throw new Error('接口规范必须提供唯一有效的 curl 示例')
      result.push({
        id: string(operation.operationId),
        method: method.toUpperCase(),
        path,
        title: typeof operation.summary === 'string' ? operation.summary : path,
        description: typeof operation.description === 'string' ? operation.description : '',
        scopes: operation['x-required-scopes'] ? list(string)(operation['x-required-scopes']) : [],
        scopeMode:
          operation['x-required-scopes-mode'] === 'by-kind'
            ? JSON.stringify(operation['x-required-scopes-by-kind'])
            : '',
        fields: [...parameters, ...fields(body.schema)],
        responseFields,
        responseExamples,
        requestExample: body.example ? JSON.stringify(body.example, null, 2) : '',
        curlExample: sample.source,
        responses: Object.entries(responses)
          .map(([status, value]) => {
            const response = object(value)
            return `${status} ${String(response.description)}${response.headers ? ` · ${Object.keys(object(response.headers)).join(', ')}` : ''}`
          })
          .join('\n')
      })
    }
  return result
}
export async function loadApiDocuments(
  group: 'resources' | 'inference',
  signal: AbortSignal
): Promise<ApiDocument[]> {
  const response = await fetch(`/openapi/${group}-v1.json`, {
    signal,
    credentials: 'omit',
    headers: { Accept: 'application/json' }
  })
  if (!response.ok || !response.headers.get('content-type')?.includes('application/json'))
    throw new Error('接口规范暂时无法加载，请重试')
  return parseOpenApiDocuments(await response.json())
}
export function parseApiDocAnchor(hash: string, anchors: string[]): string {
  let anchor = hash.replace(/^#/, '')
  try {
    anchor = decodeURIComponent(anchor)
  } catch {
    return 'api-overview'
  }
  return anchors.includes(anchor) ? anchor : 'api-overview'
}
export async function copyText(text: string): Promise<boolean> {
  try {
    await copyClipboardText(text)
    return true
  } catch {
    return false
  }
}
