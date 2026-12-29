import { readFileSync } from 'node:fs'
import { parseGraphJob } from './src/modules/knowledge/api/graph.ts'
import { parseDiagnostics } from './src/modules/knowledge/api/index.ts'

const raw = JSON.parse(readFileSync('/tmp/graph_jobs.json', 'utf8')) as unknown[]
let ok = 0
let failed = 0
for (const row of raw) {
    try {
        const job = parseGraphJob(row)
        ok += 1
        const modes = job.result && 'diagnostics' in job.result ? job.result.diagnostics?.retrieval_modes : null
        if (modes) console.log('OK', job.operation, JSON.stringify(modes))
    } catch (error) {
        failed += 1
        console.log('FAIL', (row as { operation: string }).operation, (error as Error).message)
    }
}
console.log(`total=${raw.length} ok=${ok} failed=${failed}`)

const diag = {
    candidate_count: 8,
    retrieval_channel: 'graph',
    retrieval_modes: { 'd3fec211-c5e0-40d0-9786-5a24ecb19228': 'hybrid' },
    rerank_status: 'no_candidates'
}
console.log('new backend shape ->', JSON.stringify(parseDiagnostics(diag, true)))
const legacy = {
    candidate_count: 8,
    retrieval_modes: { 'd3fec211-c5e0-40d0-9786-5a24ecb19228': 'graph' },
    rerank_status: 'no_candidates'
}
console.log('legacy shape ->', JSON.stringify(parseDiagnostics(legacy, true)))