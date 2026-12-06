const legacyPrefix = 'zhiheng:'
const currentPrefix = 'daip:'
const namespaces = new Set([
  'agent-create',
  'assistant',
  'assistant-float',
  'developer-key-issue',
  'graph-intent',
  'graph-query',
  'knowledge-attachment',
  'knowledge-invite-create',
  'knowledge-query',
  'knowledge-settings',
  'knowledge-upload',
  'model-trial',
  'notice-reads',
  'pending-knowledge-invitation',
  'primary-navigation'
])

export function migrateBrandStorage(): void {
  for (const name of ['localStorage', 'sessionStorage'] as const) {
    try {
      const storage = window[name]
      const keys = Array.from({ length: storage.length }, (_, index) => storage.key(index))
      for (const previous of keys) {
        if (!previous?.startsWith(legacyPrefix)) continue

        const suffix = previous.slice(legacyPrefix.length)
        if (!namespaces.has(suffix.split(':', 1)[0] ?? '')) continue

        const next = currentPrefix + suffix
        const value = storage.getItem(previous)
        if (value !== null && storage.getItem(next) === null) storage.setItem(next, value)
        storage.removeItem(previous)
      }
    } catch {
      // Authentication and page startup still work when browser storage is restricted.
    }
  }
}
