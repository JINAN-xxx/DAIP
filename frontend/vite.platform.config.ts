import { createHash } from 'node:crypto'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import type { Connect, Plugin } from 'vite'
import vue from '@vitejs/plugin-vue'
// Keep uncommon diagram, code and diff resources separate from the routes that use them.
// Shared navigation and workbench icons. Keep feature-specific icons on their own routes.
const workspaceIcons = new Set([
  'ApiOutlined',
  'AppstoreOutlined',
  'ArrowRightOutlined',
  'BarChartOutlined',
  'BellOutlined',
  'ClockCircleOutlined',
  'DatabaseOutlined',
  'DownOutlined',
  'FileTextOutlined',
  'KeyOutlined',
  'MenuOutlined',
  'MessageOutlined',
  'PlusOutlined',
  'RightOutlined',
  'RobotOutlined',
  'SettingOutlined',
  'TeamOutlined',
  'ThunderboltOutlined',
  'UploadOutlined',
  'WarningOutlined'
])
function vendorChunk(id: string) {
  if (id === '\0mermaid-parser-runtime') return 'mermaid-parser-runtime'
  if (
    /\/src\/modules\/(?:chat\/(?:composables|api)|work\/(?:store|composables|api)|(?:files|models|knowledge)\/api)\//.test(
      id
    )
  )
    return 'workspace-services'
  const packagePath = id.split('/node_modules/').at(-1)
  if (!packagePath || packagePath === id) return
  if (/^(?:@vue\/|vue\/|vue-router\/)/.test(packagePath)) return 'vue-runtime'
  if (
    packagePath.startsWith('@ant-design/icons-') &&
    workspaceIcons.has(packagePath.split('/').at(-1)?.replace(/\.js$/, '') ?? '')
  )
    return 'workspace-icons'
  if (
    /^ant-design-vue\/es\/(?:menu|dropdown|popover|avatar|drawer|vc-menu|vc-overflow|vc-drawer)\//.test(
      packagePath
    )
  )
    return 'workspace-navigation'
  if (packagePath.startsWith('lodash-es/')) return 'ui-utils'
  if (packagePath.startsWith('stream-markdown-parser/')) return 'markdown-parser'
  if (packagePath.startsWith('@shikijs/langs/dist/cpp-macro.')) return 'cpp-macro'
  if (/^(?:hast-|property-information|diff\/|stringify-entities)/.test(packagePath))
    return 'diff-format'
  if (/^(?:d3-|internmap\/|roughjs\/|khroma\/|marked\/|es-toolkit\/)/.test(packagePath))
    return 'diagram-utils'
}

function rendererAssets(): Plugin {
  let runtime: string | undefined
  return {
    name: 'renderer-assets',
    apply: 'build',
    enforce: 'pre',
    resolveId(source) {
      if (source === 'shiki/wasm') return '\0shiki-wasm'
      if (source === 'mermaid-parser-runtime') return '\0mermaid-parser-runtime'
    },
    load(id) {
      if (id === '\0mermaid-parser-runtime') return runtime
      if (id === '\0shiki-wasm') {
        return `import init from 'shiki/onig.wasm?init'
                export default async imports => (await init(imports)).exports`
      }
    },
    async transform(code, id) {
      // Resolve the same language module shape as Shiki's dynamic import, after reading the data.
      const language = "import('@shikijs/langs/emacs-lisp')"
      if (id.endsWith('/shiki/dist/langs.mjs') && code.includes(language)) {
        const { default: grammar } = await import('shiki/langs/emacs-lisp.mjs')
        const asset = this.emitFile({
          type: 'asset',
          name: 'emacs-lisp.json',
          source: JSON.stringify(grammar)
        })
        return code.replace(
          language,
          `fetch(import.meta.ROLLUP_FILE_URL_${asset}).then(async response => {
          if (!response.ok) throw new Error('Emacs Lisp grammar unavailable')
          return { default: await response.json() }
        })`
        )
      }
      if (!id.includes('/node_modules/@mermaid-js/parser/dist/chunks/') || code.length < 500_000)
        return
      // @mermaid-js/parser 1.2.1 bundles Langium and the generated grammars as one module.
      // This boundary has no reverse dependencies. Recheck the bridge on any upstream change.
      const expected = '5c83305b04a62463567bdf6d82d9ba9dfc3795e516d8cc848e6981504af48068'
      const split = code.indexOf('var ArchitectureGrammar;')
      if (split < 0 || createHash('sha256').update(code).digest('hex') !== expected) {
        this.error(
          'Mermaid parser changed. Verify the Langium exports and diagram rendering before updating the pinned module hash.'
        )
      }
      const symbols =
        '__name, createDefaultCoreModule, createDefaultSharedCoreModule, inject, EmptyFileSystem, lib_exports, AbstractAstReflection, loadGrammarFromJson, DefaultValueConverter, DefaultTokenBuilder'
      runtime = code.slice(0, split) + '\nexport { ' + symbols + ' }'
      return `import { ${symbols} } from 'mermaid-parser-runtime'\n` + code.slice(split)
    }
  }
}

const platformFallback: Connect.NextHandleFunction = (request, response, next) => {
  const url = request.url ?? ''
  const pathname = url.split('?')[0] ?? ''
  if (pathname === '/guide') {
    response.writeHead(301, { Location: `/guide/${url.slice(pathname.length)}` })
    response.end()
    return
  }
  if (pathname.startsWith('/guide/')) {
    if (pathname.endsWith('/')) {
      request.url = `${pathname}index.html${url.slice(pathname.length)}`
    }
    next()
    return
  }
  if (
    request.headers.accept?.includes('text/html') &&
    pathname &&
    !pathname.startsWith('/api') &&
    !/^\/(v1|docs|redoc|openapi)(\/|$)/.test(pathname) &&
    !pathname.split('/').at(-1)?.includes('.')
  )
    request.url = '/platform.html'
  next()
}
const apiProxy = Object.fromEntries(
  ['/api', '/v1', '/docs', '/redoc', '/openapi.json', '/openapi/'].map((path) => [
    path,
    { target: process.env.PLATFORM_API_TARGET ?? 'http://127.0.0.1:19090', changeOrigin: true }
  ])
)
const entryPlugin: Plugin = {
  name: 'platform-entry',
  configureServer(server) {
    server.middlewares.use(platformFallback)
  },
  configurePreviewServer(server) {
    server.middlewares.use(platformFallback)
  }
}
export default defineConfig({
  plugins: [entryPlugin, rendererAssets(), vue()],
  appType: 'mpa',
  ...(process.env.PLATFORM_VITE_CACHE_DIR ? { cacheDir: process.env.PLATFORM_VITE_CACHE_DIR } : {}),
  server: {
    ...(process.env.PLATFORM_HMR_PORT
      ? { hmr: { clientPort: Number(process.env.PLATFORM_HMR_PORT) } }
      : {}),
    proxy: apiProxy
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    rollupOptions: {
      output: {
        onlyExplicitManualChunks: true,
        manualChunks: vendorChunk
      },
      input: fileURLToPath(new URL('./platform.html', import.meta.url))
    }
  },
  preview: {
    proxy: apiProxy
  }
})
