import { ApiProblem, isProblem } from '~/utils/problem'
import type { DriveNode, LensAsset } from '~/utils/types'

// Resumable uploads for Drive and Lens. Each file gets a ticket from its app, then its bytes go to the
// transfer service with tus in chunks; an interrupted chunk resumes from the server's offset. The file
// appears in its folder or library when the last byte is committed, even if this tab is closed by then.

const CHUNK = 16 * 1024 * 1024
const PARALLEL = 2
const RETRIES = 5
// Lens sends a checksum for files up to this size, so content already in the library is not re-sent.
const HASH_LIMIT = 64 * 1024 * 1024

export type UploadState = 'queued' | 'uploading' | 'paused' | 'done' | 'failed' | 'cancelled' | 'skipped'
export type ConflictChoice = 'version' | 'rename' | 'skip'

export interface UploadItem {
  id: string
  file: File
  name: string
  parentId: string
  // Lens uploads: the library (and optionally an album) instead of a folder.
  lens: { album: string | null } | null
  // A file for a task's conversation: the task, and the id the file keeps when it is sent again. Shown there only.
  flow: { task: string; id: string } | null
  state: UploadState
  sent: number
  error: string | null
  uploadId: string | null
  token: string | null
  node: DriveNode | null
  asset: LensAsset | null
  duplicate: boolean
  choice: ConflictChoice | null
}

interface ConflictPrompt {
  name: string
  resolve: (r: { choice: ConflictChoice; all: boolean }) => void
}

export function useUploads() {
  const all = useState<UploadItem[]>('uploads', () => [])
  const items = computed(() => all.value.filter((i) => !i.flow))
  const prompt = useState<ConflictPrompt | null>('upload-conflict', () => null)
  const remembered = useState<ConflictChoice | null>('upload-choice', () => null)
  const api = useApi()
  const drive = useDrive()
  const lens = useLens()
  const { t } = useI18n()
  const errorText = useErrorText()

  const active = computed(() => items.value.filter((i) => i.state === 'uploading' || i.state === 'queued'))
  const totals = computed(() => {
    const live = items.value.filter((i) => !['cancelled', 'skipped'].includes(i.state))
    return { size: live.reduce((n, i) => n + i.file.size, 0), sent: live.reduce((n, i) => n + i.sent, 0) }
  })

  function add(files: File[], parentId: string, names?: string[], lensTarget?: { album: string | null }) {
    files.forEach((file, i) =>
      all.value.push({
        flow: null,
        id: crypto.randomUUID(),
        file,
        name: names?.[i] ?? file.name,
        parentId,
        lens: lensTarget ?? null,
        asset: null,
        duplicate: false,
        state: 'queued',
        sent: 0,
        error: null,
        uploadId: null,
        token: null,
        node: null,
        choice: null,
      }),
    )
    pump()
  }

  /** Sends a file of a task's conversation; resolves once the server has it. */
  function sendToFlow(file: File, task: string, id: string): Promise<void> {
    let item = all.value.find((i) => i.flow?.id === id)
    if (!item) {
      all.value.push({ id, file: markRaw(file), name: file.name, parentId: '', lens: null, flow: { task, id }, asset: null, duplicate: false, state: 'queued', sent: 0, error: null, uploadId: null, token: null, node: null, choice: null })
      item = all.value.find((i) => i.id === id)!
    } else if (item.state === 'failed') item.state = 'queued'
    pump()
    return new Promise((resolve, reject) => {
      const stop = watch(() => item.state, (state) => {
        if (state === 'done') resolve()
        else if (state === 'failed' || state === 'cancelled') reject((item as UploadItem & { reason?: unknown }).reason)
        else return
        nextTick(() => stop())
      }, { immediate: true })
    })
  }
  function dropFlow(id: string) {
    const item = all.value.find((i) => i.flow?.id === id)
    if (item) cancel(item)
    all.value = all.value.filter((i) => i.flow?.id !== id)
  }
  const flowProgress = (id: string) => {
    const item = all.value.find((i) => i.flow?.id === id)
    return item ? Math.round((item.sent / item.file.size) * 100) : 0
  }

  function pump() {
    const running = all.value.filter((i) => i.state === 'uploading').length
    for (const item of all.value.filter((i) => i.state === 'queued').slice(0, Math.max(0, PARALLEL - running))) {
      item.state = 'uploading'
      run(item).finally(pump)
    }
  }

  function ask(name: string): Promise<{ choice: ConflictChoice; all: boolean }> {
    if (remembered.value) return Promise.resolve({ choice: remembered.value, all: true })
    return new Promise((resolve) => (prompt.value = { name, resolve }))
  }

  function answer(choice: ConflictChoice, all: boolean) {
    if (all) remembered.value = choice
    prompt.value?.resolve({ choice, all })
    prompt.value = null
  }

  function addToLens(files: File[], album: string | null = null) {
    add(files, '', undefined, { album })
  }

  async function lensTicket(item: UploadItem) {
    const body: Record<string, unknown> = {
      filename: item.name,
      size: item.file.size,
      content_type: mediaType(item.file),
      taken_hint: new Date(item.file.lastModified || Date.now()).toISOString(),
    }
    if (item.lens?.album) body.album = item.lens.album
    // A folder upload names each file's folder (relative to the chosen one): kept for "Path" search.
    const relative = (item.file as File & { webkitRelativePath?: string }).webkitRelativePath || ''
    if (relative.includes('/')) body.folder = relative.slice(0, relative.lastIndexOf('/'))
    if (item.file.size <= HASH_LIMIT && globalThis.crypto?.subtle) {
      const digest = await crypto.subtle.digest('SHA-256', await item.file.arrayBuffer())
      body.sha256 = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('')
    }
    const answer = await api.post<{ status: string; upload_id?: string; ticket?: string; asset?: LensAsset }>('/lens/uploads', body)
    return { ...answer, status: answer.status === 'duplicate' ? 'completed' : answer.status, duplicate: answer.status === 'duplicate' }
  }

  async function ticket(item: UploadItem): Promise<{ status: string; upload_id?: string; ticket?: string; node?: DriveNode; asset?: LensAsset; duplicate?: boolean } | null> {
    if (item.lens) return lensTicket(item)
    if (item.flow) return api.post('/flow/tasks/' + item.flow.task + '/attachments', { id: item.flow.id, filename: item.name, size: item.file.size, content_type: mediaType(item.file) || 'application/octet-stream' })
    const body: Record<string, unknown> = {
      parent_id: item.parentId,
      name: item.name,
      size: item.file.size,
      content_type: item.file.type || 'application/octet-stream',
    }
    if (item.choice && item.choice !== 'skip') body.on_conflict = item.choice
    // The file's own modification time travels with it (D-176): Drive shows and sorts by it.
    if (item.file instanceof File && item.file.lastModified > 0) body.modified_at = new Date(item.file.lastModified).toISOString()
    try {
      return await api.post<{ status: string; upload_id?: string; ticket?: string; node?: DriveNode }>('/drive/uploads', body)
    } catch (e) {
      if (isProblem(e) && e.code === 'name_conflict' && !item.choice) {
        const { choice } = await ask(item.name)
        item.choice = choice
        if (choice === 'skip') return null
        return ticket(item)
      }
      throw e
    }
  }

  async function run(item: UploadItem) {
    item.error = null
    const resumed = !!item.uploadId
    try {
      if (!item.uploadId) {
        const answer = await ticket(item)
        if (!answer) return void (item.state = 'skipped')
        if (answer.status === 'completed') {
          item.sent = item.file.size
          item.node = answer.node ?? null
          item.asset = answer.asset ?? null
          item.duplicate = !!answer.duplicate
          return finish(item)
        }
        item.uploadId = answer.upload_id!
        const created = await fetch('/transfer/uploads/', {
          method: 'POST',
          headers: { 'Tus-Resumable': '1.0.0', 'Upload-Length': String(item.file.size), 'Cloudy-Upload-Ticket': answer.ticket! },
        })
        if (created.status !== 201) throw await transferProblem(created)
        item.token = created.headers.get('Cloudy-Upload-Token')
      } else {
        item.sent = await offset(item)
      }
      let failures = 0
      while (item.state === 'uploading') {
        try {
          const done = await chunk(item)
          failures = 0
          if (done) break
        } catch (e) {
          if (item.state !== 'uploading') return
          // Network trouble: wait, ask the server where it stands, continue from there.
          if (isProblem(e) && e.status > 0 && e.status < 500) throw e
          if (++failures > RETRIES) throw e
          await new Promise((r) => setTimeout(r, 1000 * 2 ** failures))
          item.sent = await offset(item).catch(() => item.sent)
        }
      }
      if (item.state !== 'uploading') return
      if (item.flow) return finish(item)
      if (item.lens) {
        const result = await api.get<{ state: string; asset: LensAsset | null; duplicate: boolean }>(`/lens/uploads/${item.uploadId}`)
        item.asset = result.asset
        item.duplicate = result.duplicate
      } else {
        item.node = (await api.get<{ state: string; node: DriveNode | null }>(`/drive/uploads/${item.uploadId}`)).node
      }
      finish(item)
    } catch (e) {
      if (item.state !== 'uploading') return
      if (item.flow) {
        ;(item as UploadItem & { reason?: unknown }).reason = e
        if (isProblem(e) && e.status >= 400 && e.status < 500) {
          item.uploadId = null // ended meanwhile: asked for again with the same id. Otherwise it resumes.
          item.sent = 0
          if (resumed) return run(item)
        }
      }
      item.state = 'failed'
      item.error = errorText(e, {
        quota_exceeded: t('drive.upload.quota'),
        file_too_large: t('drive.upload.tooLarge'),
        insufficient_storage: t('drive.upload.noSpace'),
        storage_unavailable: t('drive.upload.storageDown'),
        drive_forbidden: t('drive.upload.forbidden'),
        upload_refused: t('drive.upload.forbidden'),
        unsupported_media: t('lens.upload.unsupported'),
      })
    }
  }

  function finish(item: UploadItem) {
    item.state = 'done'
    item.sent = item.file.size
    if (item.flow) return
    if (item.lens) lens.changed()
    else drive.changed()
  }

  async function offset(item: UploadItem): Promise<number> {
    const r = await fetch(`/transfer/uploads/${item.uploadId}`, {
      method: 'HEAD',
      headers: { 'Tus-Resumable': '1.0.0', 'Cloudy-Upload-Token': item.token! },
      cache: 'no-store',
    })
    if (!r.ok) throw await transferProblem(r)
    return Number(r.headers.get('Upload-Offset') || 0)
  }

  // One PATCH with upload progress (fetch cannot report it). Resolves true after the last byte.
  function chunk(item: UploadItem): Promise<boolean> {
    const start = item.sent
    const end = Math.min(start + CHUNK, item.file.size)
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest()
      ;(item as UploadItem & { xhr?: XMLHttpRequest }).xhr = xhr
      xhr.open('PATCH', `/transfer/uploads/${item.uploadId}`)
      xhr.setRequestHeader('Tus-Resumable', '1.0.0')
      xhr.setRequestHeader('Upload-Offset', String(start))
      xhr.setRequestHeader('Content-Type', 'application/offset+octet-stream')
      xhr.setRequestHeader('Cloudy-Upload-Token', item.token!)
      xhr.upload.onprogress = (e) => (item.sent = start + e.loaded)
      xhr.onload = () => {
        if (xhr.status === 204) {
          item.sent = Number(xhr.getResponseHeader('Upload-Offset') || end)
          resolve(item.sent >= item.file.size)
        } else if (xhr.status === 201) {
          resolve(true)
        } else {
          let body: Record<string, unknown> = {}
          try {
            body = JSON.parse(xhr.responseText)
          } catch {
            // not JSON
          }
          reject(new ApiProblem(xhr.status, String(body.code || 'upload_failed'), String(body.title || xhr.statusText), body))
        }
      }
      xhr.onerror = () => reject(new ApiProblem(0, 'network_error', 'Network error'))
      xhr.onabort = () => reject(new ApiProblem(0, 'aborted', 'Aborted'))
      xhr.send(item.file.slice(start, end))
    })
  }

  async function transferProblem(r: Response) {
    const body = await r.json().catch(() => ({}))
    return new ApiProblem(r.status, String(body.code || 'upload_failed'), String(body.title || r.statusText), body)
  }

  function pause(item: UploadItem) {
    if (item.state !== 'uploading') return
    item.state = 'paused'
    ;(item as UploadItem & { xhr?: XMLHttpRequest }).xhr?.abort()
  }

  function resume(item: UploadItem) {
    if (item.state === 'paused' || item.state === 'failed') {
      item.state = 'queued'
      pump()
    }
  }

  async function cancel(item: UploadItem) {
    const was = item.state
    item.state = 'cancelled'
    ;(item as UploadItem & { xhr?: XMLHttpRequest }).xhr?.abort()
    if (item.uploadId && item.token && was !== 'done') {
      await fetch(`/transfer/uploads/${item.uploadId}`, {
        method: 'DELETE',
        headers: { 'Tus-Resumable': '1.0.0', 'Cloudy-Upload-Token': item.token },
      }).catch(() => {})
    }
  }

  function clear() {
    all.value = all.value.filter((i) => i.flow || ['queued', 'uploading', 'paused', 'failed'].includes(i.state))
    if (!items.value.length) remembered.value = null
  }

  return { items, active, totals, prompt, add, addToLens, answer, pause, resume, cancel, clear, sendToFlow, dropFlow, flowProgress }
}

// Browsers leave the type empty for some formats (HEIC on most desktops); the extension decides then.
const EXT_TYPES: Record<string, string> = {
  jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', gif: 'image/gif', webp: 'image/webp', heic: 'image/heic',
  heif: 'image/heif', avif: 'image/avif', tif: 'image/tiff', tiff: 'image/tiff', bmp: 'image/bmp',
  mp4: 'video/mp4', m4v: 'video/x-m4v', mov: 'video/quicktime', webm: 'video/webm', mkv: 'video/x-matroska', '3gp': 'video/3gpp',
  avi: 'video/x-msvideo', wmv: 'video/x-ms-wmv', asf: 'video/x-ms-asf', vob: 'video/mpeg', mpg: 'video/mpeg', mpeg: 'video/mpeg',
}
export function mediaType(file: File): string {
  // Browsers name some formats inconsistently (.vob: empty, video/dvd, video/x-ms-vob): a type Lens does not
  // know is decided by the extension.
  if (/^(image|video)\//.test(file.type) && SUPPORTED.has(file.type)) return file.type
  return EXT_TYPES[file.name.split('.').pop()?.toLowerCase() ?? ''] ?? file.type
}
const SUPPORTED = new Set(Object.values(EXT_TYPES))
export const isMediaFile = (file: File) => SUPPORTED.has(mediaType(file))
