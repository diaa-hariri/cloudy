import { ApiProblem } from '~/utils/problem'
import type { DriveNode } from '~/utils/types'

// Smart Scan on the web (D-192). A scan becomes an analysis on the server: pictures (camera or files) or one PDF go
// to the transfer service as temporary files, or a Drive file is read where it is. The proposal comes back with a
// confidence for every field; the person reviews it in Agenda's or Tempo's own form and saves it there. Nothing is
// created here. The original is saved in Drive only when the person confirms the record.

import type { Base, PageText, ScanAnalysis, ScanPage, ScanSettings, ScanSource, ScanHandoff } from '~/utils/scanprefill'

const MAX_SIDE = 3000
const CHUNK = 8 * 1024 * 1024

export function useSmartScan() {
  const api = useApi()
  const nuxt = useNuxtApp()
  // A proposal waiting for the app that will show it (Home and Drive hand over to Agenda or Tempo).
  const handoff = useState<ScanHandoff | null>('scan-handoff', () => null)

  /** Pictures are drawn upright (their orientation tag applied), turned by the person's quarter turns and kept
   * below 3000 px; the result is a JPEG. A PDF is sent as it is. */
  async function preparePicture(file: Blob, quarterTurns = 0): Promise<ScanPage> {
    const bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' })
    const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height))
    const w = Math.round(bitmap.width * scale)
    const h = Math.round(bitmap.height * scale)
    const turn = ((quarterTurns % 4) + 4) % 4
    const canvas = document.createElement('canvas')
    canvas.width = turn % 2 ? h : w
    canvas.height = turn % 2 ? w : h
    const ctx = canvas.getContext('2d')!
    ctx.translate(canvas.width / 2, canvas.height / 2)
    ctx.rotate((turn * Math.PI) / 2)
    ctx.drawImage(bitmap, -w / 2, -h / 2, w, h)
    bitmap.close()
    const blob = await new Promise<Blob>((resolve, reject) => canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('encode'))), 'image/jpeg', 0.9))
    return { blob, type: 'image/jpeg', w: canvas.width, h: canvas.height, url: URL.createObjectURL(blob) }
  }

  async function sha256(blob: Blob) {
    const digest = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())
    return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('')
  }

  /** Sends one file to the transfer service with its ticket (tus), in chunks. */
  async function send(blob: Blob, uploadId: string, ticket: string, onProgress?: (sent: number) => void) {
    const created = await fetch('/transfer/uploads/', {
      method: 'POST',
      headers: { 'Tus-Resumable': '1.0.0', 'Upload-Length': String(blob.size), 'Cloudy-Upload-Ticket': ticket },
    })
    if (created.status !== 201) throw await problemOf(created)
    const token = created.headers.get('Cloudy-Upload-Token')!
    let sent = 0
    while (sent < blob.size) {
      const r = await fetch(`/transfer/uploads/${uploadId}`, {
        method: 'PATCH',
        headers: { 'Tus-Resumable': '1.0.0', 'Upload-Offset': String(sent), 'Content-Type': 'application/offset+octet-stream', 'Cloudy-Upload-Token': token },
        body: blob.slice(sent, sent + CHUNK),
      })
      if (r.status !== 204 && r.status !== 201) throw await problemOf(r)
      sent = Number(r.headers.get('Upload-Offset') || Math.min(blob.size, sent + CHUNK))
      onProgress?.(sent)
    }
  }
  async function problemOf(r: Response) {
    const body = await r.json().catch(() => ({}))
    return new ApiProblem(r.status, String(body.code || 'upload_failed'), String(body.title || r.statusText), body)
  }

  /** Starts an analysis: pages chosen in the browser, a Drive file, or nothing else. */
  async function start(source: ScanSource, input: { pages: ScanPage[] } | { driveFile: string }, onProgress?: (fraction: number) => void) {
    const id = newId()
    const today = isoDay(new Date())
    // Proposed titles and names in the language shown (the account's own language may be unset or another).
    const lang = ['en', 'fr', 'ar'].includes(String(nuxt.$i18n.locale.value)) ? String(nuxt.$i18n.locale.value) : undefined
    if ('driveFile' in input) {
      return (await api.post<{ analysis: ScanAnalysis }>('/scan/analyses', { id, source, today, lang, drive_file: input.driveFile })).analysis
    }
    const files = await Promise.all(input.pages.map(async (p) => ({ size: p.blob.size, content_type: p.type, sha256: await sha256(p.blob) })))
    const res = await api.post<{ analysis: ScanAnalysis; uploads: { index: number; status: string; upload_id?: string; ticket?: string }[] }>('/scan/analyses', { id, source, today, lang, files })
    const total = input.pages.reduce((n, p) => n + p.blob.size, 0) || 1
    let done = 0
    for (const u of res.uploads) {
      const page = input.pages[u.index]!
      if (u.status === 'ticketed' && u.ticket && u.upload_id) {
        const before = done
        await send(page.blob, u.upload_id, u.ticket, (s) => onProgress?.((before + s) / total))
      }
      done += page.blob.size
      onProgress?.(done / total)
    }
    return res.analysis
  }

  /** Waits for the reading to finish (pictures go through the OCR worker; a few seconds to a minute). */
  async function wait(id: string, onUpdate?: (a: ScanAnalysis) => void, signal?: AbortSignal): Promise<ScanAnalysis> {
    let delay = 800
    for (;;) {
      // Once ready, the pictures' lines come with it (for the searchable PDF saved in Drive).
      const a = await api.get<ScanAnalysis>(`/scan/analyses/${id}?text=1`, { signal })
      onUpdate?.(a)
      if (a.state === 'ready' || a.state === 'expired') return a
      await new Promise((r) => setTimeout(r, delay))
      if (signal?.aborted) throw new ApiProblem(0, 'aborted', 'Aborted')
      delay = Math.min(3000, delay * 1.4)
    }
  }

  /** Ends an analysis now; its temporary files go (a copy saved in Drive stays). */
  function discard(id: string) {
    return api.del(`/scan/analyses/${id}`).catch(() => undefined)
  }

  const settings = () => api.get<ScanSettings>('/scan/settings')
  const saveSettings = (patch: Partial<{ save_original: boolean; agenda_folder: string | null; tempo_folder: string | null }>) => api.put<ScanSettings>('/scan/settings', patch)

  /** Saves the original in a Drive folder and returns the new file's id. The same bytes already sent for the
   * analysis are recognised and not sent again; several pictures become one PDF. */
  async function saveOriginal(original: NonNullable<Base['original']>, named = false): Promise<string> {
    // A PDF chosen as it is stays as it is (the bytes already sent are recognised, not sent again); pictures, one or
    // several, become one searchable PDF with every page in order.
    const asIs = original.pages.length === 1 && original.pages[0]!.type === 'application/pdf'
    const blob = asIs ? original.pages[0]!.blob : await picturesToPdf(original.pages, original.text)
    const type = 'application/pdf'
    const ext = 'pdf'
    const answer = await api.post<{ status: string; upload_id?: string; ticket?: string; node?: DriveNode }>('/drive/uploads', {
      parent_id: original.folder,
      name: `${original.name}.${ext}`,
      size: blob.size,
      content_type: type,
      sha256: await sha256(blob),
      on_conflict: 'rename',
      // Already named by Smart Scan in Automatic mode: Drive does not read it a second time to rename it.
      source: { v: 1, kind: 'scan', client: 'web', ...(named ? { naming: 'off' } : {}) },
    })
    if (answer.status === 'completed' && answer.node) return answer.node.id
    await send(blob, answer.upload_id!, answer.ticket!)
    // The file appears in its folder when the last byte is committed (a moment later on a busy server).
    for (let n = 0, delay = 300; n < 40; n++, delay = Math.min(2000, delay * 1.5)) {
      const r = await api.get<{ state: string; node: DriveNode | null }>(`/drive/uploads/${answer.upload_id}`)
      if (r.node) return r.node.id
      if (r.state === 'failed' || r.state === 'cancelled') break
      await new Promise((res) => setTimeout(res, delay))
    }
    throw new ApiProblem(504, 'upload_pending', 'The file is still being stored')
  }

  return { handoff, preparePicture, start, wait, discard, settings, saveSettings, saveOriginal }
}

// --- the pages as one searchable PDF -------------------------------------------------------------------------------


const TO_UNICODE = `/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Adobe-Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<0000> <FFFF>
endcodespacerange
1 beginbfrange
<0000> <FFFF> <0000>
endbfrange
endcmap
CMapName currentdict /CMap defineresource pop
end
end`

/** One PDF page per picture, in order: the JPEG embedded as it is (DCTDecode, no re-encoding) at 200 dpi, and under
 * it the lines read on it as invisible text (render mode 3), each stretched to its place, so the PDF can be searched
 * and its text selected, like the scanner's (ocrmypdf) and the iPhone's. The text uses a glyphless Unicode font
 * (Identity-H, code = UTF-16 unit, ToUnicode identity): any script, nothing drawn, nothing embedded. */
export async function picturesToPdf(pages: ScanPage[], texts: (PageText | null)[] = []): Promise<Blob> {
  const enc = new TextEncoder()
  const parts: Uint8Array[] = []
  const offsets: number[] = []
  let length = 0
  const push = (p: Uint8Array | string) => {
    const b = typeof p === 'string' ? enc.encode(p) : p
    parts.push(b)
    length += b.length
  }
  const obj = (id: number, body: (Uint8Array | string)[]) => {
    offsets[id] = length
    push(`${id} 0 obj\n`)
    body.forEach(push)
    push('\nendobj\n')
  }
  const hex = (text: string) => [...text].map((ch) => {
    const c = ch.codePointAt(0)!
    if (c <= 0xffff) return c.toString(16).padStart(4, '0')
    const v = c - 0x10000
    return (0xd800 + (v >> 10)).toString(16) + (0xdc00 + (v & 0x3ff)).toString(16)
  }).join('')
  const units = (text: string) => [...text].reduce((n, ch) => n + (ch.codePointAt(0)! > 0xffff ? 2 : 1), 0)
  const n2 = (v: number) => (Math.round(v * 100) / 100).toString()

  push(new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x35, 0x0a, 0x25, 0xe2, 0xe3, 0xcf, 0xd3, 0x0a])) // %PDF-1.5 + binary marker
  const first = 7
  obj(1, ['<< /Type /Catalog /Pages 2 0 R >>'])
  obj(2, [`<< /Type /Pages /Kids [${pages.map((_, i) => `${first + i * 3} 0 R`).join(' ')}] /Count ${pages.length} >>`])
  obj(3, ['<< /Type /Font /Subtype /Type0 /BaseFont /GlyphLessFont /Encoding /Identity-H /DescendantFonts [4 0 R] /ToUnicode 6 0 R >>'])
  obj(4, ['<< /Type /Font /Subtype /CIDFontType2 /BaseFont /GlyphLessFont /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /FontDescriptor 5 0 R /DW 500 /CIDToGIDMap /Identity >>'])
  obj(5, ['<< /Type /FontDescriptor /FontName /GlyphLessFont /Flags 5 /FontBBox [0 0 500 1000] /ItalicAngle 0 /Ascent 1000 /Descent 0 /CapHeight 1000 /StemV 80 >>'])
  obj(6, [`<< /Length ${enc.encode(TO_UNICODE).length} >>\nstream\n${TO_UNICODE}\nendstream`])
  for (const [i, p] of pages.entries()) {
    const id = first + i * 3
    const pw = (p.w * 72) / 200
    const ph = (p.h * 72) / 200
    obj(id, [`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${n2(pw)} ${n2(ph)}] /Resources << /XObject << /Im0 ${id + 1} 0 R >> /Font << /F1 3 0 R >> >> /Contents ${id + 2} 0 R >>`])
    const bytes = new Uint8Array(await p.blob.arrayBuffer())
    obj(id + 1, [`<< /Type /XObject /Subtype /Image /Width ${p.w} /Height ${p.h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${bytes.length} >>\nstream\n`, bytes, '\nendstream'])
    let draw = `q ${n2(pw)} 0 0 ${n2(ph)} 0 0 cm /Im0 Do Q\n`
    for (const line of texts[i]?.lines || []) {
      const text = line.t.trim()
      if (!text) continue
      const size = Math.max(1, (line.s / 1000) * ph)
      const width = (line.w / 1000) * pw
      const natural = units(text) * 0.5 * size
      const stretch = natural > 0 ? Math.max(1, Math.min(1000, (width / natural) * 100)) : 100
      const x = (line.x / 1000) * pw
      const baseline = ph - (line.y / 1000) * ph - size * 0.8
      draw += `BT 3 Tr /F1 ${n2(size)} Tf ${n2(stretch)} Tz 1 0 0 1 ${n2(x)} ${n2(baseline)} Tm <${hex(text)}> Tj ET\n`
    }
    obj(id + 2, [`<< /Length ${enc.encode(draw).length} >>\nstream\n${draw}endstream`])
  }
  const xref = length
  const count = first + pages.length * 3
  push(`xref\n0 ${count}\n0000000000 65535 f \n`)
  for (let id = 1; id < count; id++) push(`${String(offsets[id]).padStart(10, '0')} 00000 n \n`)
  push(`trailer\n<< /Size ${count} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`)
  return new Blob(parts as BlobPart[], { type: 'application/pdf' })
}
