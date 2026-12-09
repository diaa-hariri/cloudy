// Moves every inline <script> of the generated HTML into a same-origin file, so the edge can send a
// Content-Security-Policy with `script-src 'self'` (no 'unsafe-inline', no hashes to keep in sync).
// Order and attributes are preserved; JSON data blocks are not executed and stay inline.
// `<link rel="prefetch">` hints are dropped: Firefox checks them against `default-src 'none'` and reports
// a CSP violation; they only warm the cache for later chunks, which still load normally.
import { createHash } from 'node:crypto'
import { readdirSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { join } from 'node:path'

const root = process.argv[2]
if (!root) throw new Error('usage: externalize-inline-scripts.mjs <output dir>')
const outDir = join(root, '_nuxt')
mkdirSync(outDir, { recursive: true })

const INLINE = /<script(\s[^>]*)?>([\s\S]*?)<\/script>/g
const PREFETCH = /<link\s[^>]*rel="prefetch"[^>]*>/g
let moved = 0
let hints = 0
for (const name of readdirSync(root).filter((f) => f.endsWith('.html'))) {
  const path = join(root, name)
  const html = readFileSync(path, 'utf8').replace(INLINE, (tag, attrs = '', body) => {
    if (/\ssrc=/.test(attrs) || /type="application\/(ld\+)?json"/.test(attrs) || !body.trim()) return tag
    if (/type="importmap"/.test(attrs)) throw new Error(`${name}: import maps only work inline; disable them`)
    const file = `inline.${createHash('sha256').update(body).digest('hex').slice(0, 16)}.js`
    writeFileSync(join(outDir, file), body)
    moved++
    return `<script${attrs} src="/_nuxt/${file}"></script>`
  })
  if (/\son[a-z]+=/i.test(html)) throw new Error(`${name}: inline event handler attribute left`)
  writeFileSync(path, html.replace(PREFETCH, () => ((hints++), '')))
}
console.log(`externalized ${moved} inline script(s), dropped ${hints} prefetch hint(s)`)
