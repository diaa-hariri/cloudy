// Smart Scan's answer and the forms' proposals (D-192): pure code, no Nuxt imports, so the shared scan contract
// (tests/scan-contract, also decoded by the iPhone tests) runs against it in Node.


export type ScanSource = 'agenda' | 'tempo' | 'drive' | 'home'
export type ScanApp = 'agenda' | 'tempo' | 'drive'
export type Confidence = 'high' | 'medium' | 'low'
export interface ScanField<T = string> { value: T | null; confidence: Confidence; line: number | null; alternatives: T[]; note: string | null }
type Repeat = { freq: 'daily' | 'weekly' | 'monthly' | 'yearly'; interval: number }
/** An account of this server that can use Agenda, matched by name in the document. */
export interface ScanAccount { id: string; name: string }
export interface ScanAppointmentItem { date: ScanField; start: ScanField | null; end: ScanField | null; professional?: ScanField | null; location?: ScanField | null }
export interface ScanAppointment {
  title: ScanField | null
  purpose: ScanField | null
  date: ScanField | null
  start: ScanField | null
  end: ScanField | null
  location: ScanField | null
  organisation: ScanField | null
  professional: ScanField | null
  person_name: ScanField | null
  /** The matched account: `value` only when exactly one account of this server matches, candidates otherwise. */
  person_account: ScanField<ScanAccount> | null
  instructions: ScanField<string[]> | null
  items: ScanAppointmentItem[]
  /** Appointments clear enough to be created without a review (server's rules, D-195). */
  auto?: { ready: number[]; review: number[]; assignee: ScanAccount | null } | null
}
export interface ScanObligationItem { due_date: ScanField; amount: ScanField<number> | null }
export interface ScanObligation {
  title: ScanField | null
  document_type: ScanField | null
  issuer: ScanField | null
  amount: ScanField<number> | null
  currency: ScanField | null
  suggested_due: ScanField | null
  recurrence: ScanField<Repeat> | null
  instructions: ScanField<string[]> | null
  paid_note: ScanField<boolean> | null
  items: ScanObligationItem[]
}
export interface ScanResult {
  language: string
  empty: boolean
  classification: { kind: string; destination: ScanApp | null; confidence: Confidence; suggestion: ScanApp | null }
  appointment: ScanAppointment
  obligation: ScanObligation
  pages: number
  uncertain_lines: number
  unread_pages?: number
  /** The original's name from Drive's naming engine and the person's mode (off, suggest, auto). */
  document_name?: { mode: 'off' | 'suggest' | 'auto'; name: string | null } | null
}
export interface ScanDuplicate { app: 'agenda' | 'tempo'; id: string; title: string; start_at?: string | null; due?: string | null; draft: boolean }
export interface ScanAnalysis {
  id: string
  source: ScanSource
  state: 'uploading' | 'reading' | 'ready' | 'expired'
  pages: number
  pages_read: number
  expires_at: string
  destinations: ScanApp[]
  drive_file: string | null
  result: ScanResult | null
  duplicates: ScanDuplicate[]
  /** With `?text=1` once ready: the lines read on each picture, for the searchable PDF. */
  text?: (PageText | null)[]
}
export interface LinkedDocument {
  id: string
  available: boolean
  name?: string
  content_type?: string | null
  size?: number
  parent_id?: string | null
  thumb?: string | null
  preview?: string | null
}
export interface ScanSettings {
  drive: boolean
  save_original: boolean
  agenda_folder: { id: string; name: string | null; available: boolean } | null
  tempo_folder: { id: string; name: string | null; available: boolean } | null
}
/** One page ready to send: a JPEG made in the browser (turned upright) or the PDF as chosen. */
export interface ScanPage { blob: Blob; type: string; w: number; h: number; url: string | null }

/** What the review hands to Agenda's or Tempo's form. `uncertain` names the form fields to confirm. */
export interface Base {
  analysis: string
  /** A Drive file the scan came from: linked as it is, never copied. */
  document: string | null
  documentName: string | null
  /** Pages to save in Drive when the record is saved; null when nothing is saved. */
  original: { pages: ScanPage[]; text: (PageText | null)[]; folder: string; folderName: string; name: string } | null
  uncertain: string[]
  notes: string
}
export interface AgendaScanPrefill extends Base {
  title: string
  date: string | null
  dates: string[]
  start: string | null
  end: string | null
  location: string | null
  people: string[]
}
export interface TempoScanPrefill extends Base {
  title: string
  due: string | null
  amount: number | null
  currency: string | null
  repeat: Repeat | null
  paid: boolean
}
export type ScanHandoff = { app: 'agenda'; prefill: AgendaScanPrefill } | { app: 'tempo'; prefill: TempoScanPrefill }


/** Lines read on one picture: text and place in thousandths of the page (the server's OCR, D-192). */
export interface PageText { lines: { t: string; x: number; y: number; w: number; s: number }[] }

const unsure = (f: ScanField<unknown> | null | undefined) => !!f && (f.confidence !== 'high' || f.value === null || f.alternatives.length > 0)

// --- proposals for the forms --------------------------------------------------------------------------------------

/** Agenda's form from an analysis. `item` picks one of several dates the document lists (never all silently). */
export function agendaPrefill(a: ScanAnalysis, item: number | null, extra: Pick<Base, 'document' | 'documentName' | 'original'>): AgendaScanPrefill {
  const r = a.result!.appointment
  const chosen = item !== null ? r.items[item] : null
  const date = chosen ? chosen.date : r.date
  const start = chosen ? chosen.start : r.start
  const end = chosen ? chosen.end : r.end
  const uncertain: string[] = []
  if (!r.title?.value || unsure(r.title)) uncertain.push('title')
  if (!date?.value || (!chosen && unsure(date)) || (chosen && date.confidence !== 'high')) uncertain.push('date')
  if (start && unsure(start) && start.value) uncertain.push('start')
  if (r.location && unsure(r.location)) uncertain.push('location')
  const notes = [r.professional?.value, r.organisation?.value, ...(r.instructions?.value || [])].filter((v) => v && v !== r.title?.value)
  return {
    analysis: a.id,
    ...extra,
    title: r.title?.value || '',
    date: date?.value || null,
    dates: !chosen && date && !date.value ? date.alternatives : date?.alternatives || [],
    start: start?.value || null,
    end: end?.value || null,
    location: r.location?.value || null,
    people: r.person_account?.value ? [r.person_account.value.id] : [],
    uncertain,
    notes: [...new Set(notes)].join('\n'),
  }
}

/** Tempo's form from an analysis. `item` picks one instalment when the document lists several. */
export function tempoPrefill(a: ScanAnalysis, item: number | null, extra: Pick<Base, 'document' | 'documentName' | 'original'>): TempoScanPrefill {
  const o = a.result!.obligation
  const chosen = item !== null ? o.items[item] : null
  const due = chosen ? chosen.due_date : o.suggested_due
  const amount = chosen ? chosen.amount : o.amount
  const uncertain: string[] = []
  if (!o.title?.value || unsure(o.title)) uncertain.push('title')
  if (!due?.value || unsure(due)) uncertain.push('due')
  if (amount && unsure(amount)) uncertain.push('amount')
  if (o.recurrence) uncertain.push('repeat') // a repetition is always confirmed
  const notes = [o.issuer?.value !== o.title?.value ? o.issuer?.value : null, ...(o.instructions?.value || [])].filter(Boolean)
  return {
    analysis: a.id,
    ...extra,
    title: o.title?.value || '',
    due: due?.value || null,
    amount: amount?.value ?? null,
    currency: amount?.value != null ? o.currency?.value || null : null,
    repeat: o.recurrence?.value || null,
    paid: !!o.paid_note?.value,
    uncertain,
    notes: [...new Set(notes)].join('\n'),
  }
}

