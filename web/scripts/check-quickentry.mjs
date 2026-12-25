// Shared quick-entry vectors (tests/quick-entry, also run by the iPhone tests) against the web parser.
// Node 24 strips the TypeScript types. VECTORS overrides the path (the build container mounts them).
import { readFileSync } from 'node:fs'
import { deepStrictEqual } from 'node:assert'
import { parseAgenda, parseFlow, parseItems, parseTempo } from '../app/utils/quickentry.ts'

const v = JSON.parse(readFileSync(process.env.VECTORS || new URL('../../tests/quick-entry/vectors.json', import.meta.url)))
process.env.TZ ||= 'Europe/Zurich'
const now = new Date(v.now)
const people = [{ id: 'sam', name: 'Sam Rivera' }, { id: 'noah', name: 'Noah Arnaud' }]
let failed = 0
function check(kind, c, got) {
  try {
    deepStrictEqual(got, c.out)
  } catch {
    failed++
    console.log(`FAIL ${kind}: ${c.in}\n  want ${JSON.stringify(c.out)}\n  got  ${JSON.stringify(got)}`)
  }
}
for (const c of v.basket) check('basket', c, parseItems(c.in))
for (const c of v.agenda) check('agenda', c, parseAgenda(c.in, { now, lang: c.lang, people }))
for (const c of v.tempo) check('tempo', c, parseTempo(c.in, { now, lang: c.lang }))
for (const c of v.flow) check('flow', c, parseFlow(c.in, { now, lang: c.lang, projects: v.flowProjects, ignore: c.ignore }))
const total = v.basket.length + v.agenda.length + v.tempo.length + v.flow.length
console.log(`${total - failed}/${total} quick-entry vectors`)
process.exit(failed ? 1 : 0)
