// Smart Scan contract (tests/scan-contract, also decoded by the iPhone tests): the server's real answers through
// the web's prefill. Node 24 strips the TypeScript types. CONTRACT overrides the folder (the build container).
import { readFileSync } from 'node:fs'
import { deepStrictEqual } from 'node:assert'
import { agendaPrefill, tempoPrefill } from '../app/utils/scanprefill.ts'

const dir = process.env.CONTRACT || new URL('../../tests/scan-contract/', import.meta.url).pathname
const docs = JSON.parse(readFileSync(`${dir}/documents.json`)).cases
const { analyses } = JSON.parse(readFileSync(`${dir}/analyses.json`))
const extra = { document: null, documentName: null, original: null }
let failed = 0
let checks = 0
function check(name, want, got) {
  checks++
  try {
    deepStrictEqual(got, want)
  } catch {
    failed++
    console.log(`FAIL ${name}\n  want ${JSON.stringify(want)}\n  got  ${JSON.stringify(got)}`)
  }
}
// The form drops the person who saves it (the creator is always concerned), as EventSheet does.
const agenda = (a, item, me) => {
  const p = agendaPrefill(a, item, extra)
  return { ...p, people: p.people.filter((id) => id !== me) }
}
const pick = (got, want) => Object.fromEntries(Object.keys(want).map((k) => [k, got[k]]))
for (const c of docs) {
  const a = analyses[c.name]
  if (!a) {
    failed++
    console.log(`FAIL ${c.name}: missing from analyses.json (./cloudy.sh scan-contract)`)
    continue
  }
  const e = c.expect
  if (e.agenda) check(`${c.name} agenda`, e.agenda, pick(agenda(a, null, c.me), e.agenda))
  for (const i of e.agenda_items || []) {
    const { item, ...want } = i
    check(`${c.name} agenda item ${item}`, want, pick(agenda(a, item, c.me), want))
  }
  if (e.tempo) check(`${c.name} tempo`, e.tempo, pick(tempoPrefill(a, null, extra), e.tempo))
  if (e.auto !== undefined) check(`${c.name} auto`, e.auto, a.result.appointment.auto ?? null)
}
console.log(`${checks - failed}/${checks} scan contract checks`)
process.exit(failed ? 1 : 0)
