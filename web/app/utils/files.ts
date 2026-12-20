// File kinds for icons and previews, from the content type and the name.
export type FileKind = 'folder' | 'image' | 'video' | 'audio' | 'pdf' | 'text' | 'archive' | 'document' | 'sheet' | 'slides' | 'code' | 'other'

const TEXT_EXT = /\.(txt|md|markdown|csv|tsv|log|json|ya?ml|toml|ini|xml|html?|css|js|ts|py|go|rs|java|c|h|cpp|sh|sql|vue|svg)$/i
const CODE_EXT = /\.(json|ya?ml|toml|ini|xml|html?|css|js|ts|py|go|rs|java|c|h|cpp|sh|sql|vue)$/i

export function fileKind(node: { kind: string; name: string; content_type: string | null }): FileKind {
  if (node.kind === 'folder') return 'folder'
  const ct = node.content_type || ''
  const name = node.name
  if (ct.startsWith('image/')) return 'image'
  if (ct.startsWith('video/')) return 'video'
  if (ct.startsWith('audio/')) return 'audio'
  if (ct === 'application/pdf' || /\.pdf$/i.test(name)) return 'pdf'
  if (/zip|x-tar|gzip|x-7z|x-rar|compressed/.test(ct) || /\.(zip|tar|gz|tgz|7z|rar)$/i.test(name)) return 'archive'
  if (/spreadsheet|excel|csv/.test(ct) || /\.(xlsx?|ods|numbers|csv)$/i.test(name)) return 'sheet'
  if (/presentation|powerpoint/.test(ct) || /\.(pptx?|odp|key)$/i.test(name)) return 'slides'
  if (/word|opendocument\.text|rtf/.test(ct) || /\.(docx?|odt|rtf|pages)$/i.test(name)) return 'document'
  if (CODE_EXT.test(name)) return 'code'
  if (ct.startsWith('text/') || TEXT_EXT.test(name)) return 'text'
  return 'other'
}

export const KIND_ICON: Record<FileKind, string> = {
  folder: 'i-lucide-folder',
  image: 'i-lucide-image',
  video: 'i-lucide-film',
  audio: 'i-lucide-music',
  pdf: 'i-lucide-file-text',
  text: 'i-lucide-file-text',
  archive: 'i-lucide-file-archive',
  document: 'i-lucide-file-type',
  sheet: 'i-lucide-file-spreadsheet',
  slides: 'i-lucide-presentation',
  code: 'i-lucide-file-code',
  other: 'i-lucide-file',
}

// Design tint per kind (prototype DT map): a tinted tile with the matching foreground, from the tokens.
export type Tone = 'ok' | 'info' | 'vio' | 'mem' | 'err' | 'gray'
// Folder colours, in the pickers' order; a folder without one is green on every client (D-114).
export const FOLDER_TONES: Tone[] = ['ok', 'info', 'vio', 'mem', 'err', 'gray']
export const DEFAULT_FOLDER_TONE: Tone = 'ok'
export const KIND_TINT: Record<FileKind, Tone> = {
  folder: 'ok',
  image: 'vio',
  video: 'mem',
  audio: 'vio',
  pdf: 'err',
  text: 'info',
  archive: 'mem',
  document: 'info',
  sheet: 'ok',
  slides: 'mem',
  code: 'info',
  other: 'gray',
}
export const toneStyle = (tone: Tone) =>
  tone === 'gray' ? { background: 'var(--ui-bg-elevated)', color: 'var(--ui-text-highlighted)' } : { background: `var(--tint-${tone})`, color: `var(--fg-${tone})` }

// Filter chips of Drive lists (design: Tout, Dossiers, Documents, PDF, Tableurs, Images, Vidéo et audio, Archives).
export const DRIVE_FILTERS = ['all', 'folder', 'doc', 'pdf', 'sheet', 'image', 'media', 'archive'] as const
export type DriveFilter = (typeof DRIVE_FILTERS)[number]
export const FILTER_ICON: Record<DriveFilter, string> = {
  all: 'i-lucide-layout-grid',
  folder: 'i-lucide-folder',
  doc: 'i-lucide-file-text',
  pdf: 'i-lucide-file-text',
  sheet: 'i-lucide-table',
  image: 'i-lucide-image',
  media: 'i-lucide-play',
  archive: 'i-lucide-archive',
}
export function matchesFilter(kind: FileKind, f: DriveFilter) {
  if (f === 'all') return true
  if (f === 'doc') return ['document', 'text', 'code', 'slides'].includes(kind)
  if (f === 'media') return kind === 'video' || kind === 'audio'
  return kind === f
}

export function previewable(kind: FileKind) {
  return ['image', 'video', 'audio', 'text', 'code', 'pdf'].includes(kind)
}
