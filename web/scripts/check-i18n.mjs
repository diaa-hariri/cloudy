// Localisation checks for the web app (run by `npm run i18n:check`, part of every web build):
//  1. en, fr and ar have exactly the same keys;
//  2. every message keeps the placeholders of the English one ({name}, {count}…), in every plural form;
//  3. plural forms: English 2 or 3, French 2 or 3, Arabic the 6 CLDR forms (i18n/plurals.ts);
//  4. Arabic uses the Arabic product names (كلاودي, عدستي, مساحتي, سلّتي, مواعيدي, تذكيراتي), never the Latin ones;
//  5. French puts a narrow no-break space before : ; ! ? and inside « », never a plain space;
//  6. no French or Arabic message is an untranslated copy of the English one, outside an allow-list;
//  7. no hard-coded English text in Vue templates (text nodes and common text attributes), no product names glued in code;
//  8. no unused messages.
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { arabicPlural, frenchPlural } from '../i18n/plurals.ts'

const root = new URL('..', import.meta.url).pathname
const load = (l) => JSON.parse(readFileSync(join(root, 'i18n/locales', `${l}.json`), 'utf8'))
const flat = (o, p = '', out = {}) => {
  for (const [k, v] of Object.entries(o)) {
    const key = p ? `${p}.${k}` : k
    if (v && typeof v === 'object') flat(v, key, out)
    else out[key] = String(v)
  }
  return out
}
const L = { en: flat(load('en')), fr: flat(load('fr')), ar: flat(load('ar')) }
const problems = []
const fail = (msg) => problems.push(msg)

// 1. keys
for (const l of ['fr', 'ar']) {
  for (const k of Object.keys(L.en)) if (!(k in L[l])) fail(`${l}: missing ${k}`)
  for (const k of Object.keys(L[l])) if (!(k in L.en)) fail(`${l}: extra ${k}`)
}

// 2–3. placeholders and plural forms
const holders = (s) => new Set([...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]))
const forms = (s) => s.split(' | ')
for (const [k, en] of Object.entries(L.en)) {
  const plural = forms(en).length > 1
  const wanted = holders(en)
  for (const l of ['fr', 'ar']) {
    const v = L[l][k]
    if (v === undefined) continue
    const got = holders(v)
    // A plural message may leave the number out of a form that names it ("one", "two"); others keep them all.
    for (const h of got) if (!wanted.has(h)) fail(`${l}: ${k} has {${h}}, not in English`)
    if (!plural) for (const h of wanted) if (!got.has(h)) fail(`${l}: ${k} lacks {${h}}`)
    else if (![...wanted].every((h) => forms(v).some((f) => f.includes(`{${h}}`)))) fail(`${l}: ${k} never shows ${[...wanted].join(', ')}`)
  }
  if (!plural) continue
  if (![2, 3].includes(forms(en).length)) fail(`en: ${k} has ${forms(en).length} plural forms`)
  if (![2, 3].includes(forms(L.fr[k] ?? '').length)) fail(`fr: ${k} should have 2 or 3 plural forms`)
  if (forms(L.ar[k] ?? '').length !== 6) fail(`ar: ${k} should have the 6 CLDR plural forms (zero | one | two | few | many | other)`)
}
for (const [k, v] of Object.entries(L.ar)) if (forms(v).length > 1 && forms(L.en[k] ?? '').length === 1) fail(`ar: ${k} is plural but English is not`)

// The rules themselves (CLDR examples).
const cases = [[0, 0], [1, 1], [2, 2], [3, 3], [10, 3], [11, 4], [99, 4], [100, 5], [102, 5], [103, 3], [111, 4], [1000, 5]]
for (const [n, i] of cases) if (arabicPlural(n, 6) !== i) fail(`arabicPlural(${n}) should be form ${i}`)
for (const [n, i] of [[0, 0], [1, 0], [2, 1], [1.5, 0]]) if (frenchPlural(n, 2) !== i) fail(`frenchPlural(${n}, 2) should be form ${i}`)

// 4. Arabic product names
for (const [k, v] of Object.entries(L.ar)) if (/\b(Cloudy|Lens|Drive|Basket|Agenda|Tempo|Flow)\b/.test(v)) fail(`ar: ${k} uses a Latin product name: ${v.slice(0, 80)}`)

// 5. French typography
for (const [k, v] of Object.entries(L.fr)) {
  if (/ [:;!?](\s|$)/.test(v) || /« | »/.test(v)) fail(`fr: ${k} needs a narrow no-break space (U+202F), not a space: ${v.slice(0, 80)}`)
}

// 6. untranslated copies: technical terms, names and formats that read the same in every language.
const same = new Set(readFileSync(join(root, 'scripts/i18n-same.txt'), 'utf8').split('\n').map((s) => s.trim()).filter((s) => s && !s.startsWith('#')))
for (const l of ['fr', 'ar']) {
  for (const [k, en] of Object.entries(L.en)) {
    const v = L[l][k]
    if (v !== en || !/[A-Za-z]{3}/.test(en.replace(/\{\w+\}/g, ''))) continue
    if (!same.has(`${l}:${k}`) && !same.has(`*:${k}`)) fail(`${l}: ${k} is the English text (translate it, or list it in scripts/i18n-same.txt): ${en.slice(0, 60)}`)
  }
}

// 7. hard-coded English in Vue templates
const vue = []
const walk = (d) => {
  for (const f of readdirSync(d)) {
    const p = join(d, f)
    if (statSync(p).isDirectory()) walk(p)
    else if (p.endsWith('.vue')) vue.push(p)
  }
}
walk(join(root, 'app'))
for (const file of vue) {
  const src = readFileSync(file, 'utf8')
  // Product names glued to text in scripts ("Trash · Drive"): they must come from apps.*.name / brand.name.
  for (const m of src.matchAll(/['"`][^'"`\n]*·\s*(?:Cloudy|Lens|Drive)['"`]/g)) fail(`${file.slice(root.length)}: product name in code, use t('apps.…name'): ${m[0]}`)
  // Dates and numbers follow the app's language (Western digits in Arabic, D-184), not the browser's.
  for (const m of src.matchAll(/\.toLocale(?:Date|Time)?String\(\s*\)/g)) fail(`${file.slice(root.length)}: ${m[0]} uses the browser's locale, use useFormat()`)
  const tpl = src.match(/<template>([\s\S]*)<\/template>\s*(<style|$)/)?.[1]
  if (!tpl) continue
  // Comments, interpolations and code samples (commands, keys) are not interface text.
  const text = tpl
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/<(code|pre|kbd)\b[\s\S]*?<\/\1>/g, ' ')
    .replace(/\{\{[\s\S]*?\}\}/g, ' ')
  const rel = file.slice(root.length)
  for (const m of text.matchAll(/>([^<>]+)</g)) {
    const t = m[1].trim()
    if (/[A-Za-z]{2,}\s+[A-Za-z]{2,}/.test(t) || /^[A-Z][a-z]{2,}$/.test(t)) fail(`${rel}: text not translated: "${t.slice(0, 60)}"`)
  }
  for (const m of text.matchAll(/\s(?:label|title|placeholder|aria-label|alt|description)="([^"]*[A-Za-z]{3}[^"]*)"/g)) {
    if (!/^(i-|https?:|[\w.-]+@|\d)/.test(m[1]) && /\s/.test(m[1])) fail(`${rel}: attribute not translated: "${m[1].slice(0, 60)}"`)
  }
}

// 8. no unused messages: each key is named in the code, or sits under a prefix the code builds
//    (`lens.done.${action}`, 'notifications.kinds.' + kind).
{
  let code = ''
  for (const file of vue) code += readFileSync(file, 'utf8') + '\n'
  const tsWalk = (d) => {
    for (const f of readdirSync(d)) {
      const p = join(d, f)
      if (statSync(p).isDirectory()) tsWalk(p)
      else if (p.endsWith('.ts')) code += readFileSync(p, 'utf8') + '\n'
    }
  }
  tsWalk(join(root, 'app'))
  const prefixes = [...new Set([...code.matchAll(/['"`]([a-zA-Z]\w*(?:\.\w+)*[._])(?:\$\{|['"`]\s*\+)/g)].map((m) => m[1]))]
  for (const k of Object.keys(L.en)) {
    if (code.includes(`'${k}'`) || code.includes(`"${k}"`) || code.includes('`' + k + '`') || prefixes.some((p) => k.startsWith(p))) continue
    fail(`en: ${k} is not used by the interface (remove it, or use it)`)
  }
}

// The rules as vue-i18n applies them (in the build, where vue-i18n is installed).
try {
  const { createI18n } = await import('vue-i18n')
  const i18n = createI18n({ legacy: false, locale: 'ar', messages: { ar: load('ar'), fr: load('fr') }, pluralRules: { ar: arabicPlural, fr: frenchPlural } })
  const t = (l, k, n) => { i18n.global.locale.value = l; return i18n.global.t(k, n) }
  const expect = [['ar', 'drive.filesCount', 2, 'ملفان'], ['ar', 'drive.filesCount', 5, '5 ملفات'], ['ar', 'drive.filesCount', 11, '11 ملفًا'], ['ar', 'drive.filesCount', 100, '100 ملف'], ['fr', 'drive.filesCount', 0, L.fr['drive.filesCount'].split(' | ')[0]]]
  for (const [l, k, n, want] of expect) if (t(l, k, n) !== want) fail(`vue-i18n ${l} ${k}(${n}) gave "${t(l, k, n)}", expected "${want}"`)
} catch (e) {
  if (e?.code !== 'ERR_MODULE_NOT_FOUND') throw e
  console.log('i18n-check: vue-i18n not installed here, rendering check skipped')
}

if (problems.length) {
  for (const p of problems) console.error(`FAIL  ${p}`)
  console.error(`i18n-check: ${problems.length} problem(s)`)
  process.exit(1)
}
console.log(`i18n-check: ${Object.keys(L.en).length} keys in en, fr, ar; plurals, placeholders, names, typography and templates OK`)
