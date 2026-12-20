import type { DriveGrant, DriveNode, DriveVersion } from '~/utils/types'
import type { ArchiveLink } from '~/utils/download'

// A name proposed for a scanned document from its content (D-174).
export type ScanNameSuggestion = { id: string; name: string; suggestion: string; type: string | null; fields: string[]; parent_id: string; updated_at: string }
export type ScanNaming = { mode: 'off' | 'suggest' | 'auto'; known_people: string[] }

// Drive API calls and the shared "something changed, reload" signal.
export function useDrive() {
  const api = useApi()
  const revision = useState('drive-revision', () => 0)
  const changed = () => revision.value++

  return {
    revision,
    changed,
    root: () => api.get<DriveNode>('/drive/root'),
    node: (id: string) => api.get<DriveNode>(`/drive/nodes/${id}`),
    children: (id: string, sort = 'name', order = 'asc', offset = 0) =>
      api.get<{ folder: DriveNode; items: DriveNode[]; total: number; next_offset: number | null }>(
        `/drive/nodes/${id}/children?sort=${sort}&order=${order}&limit=500&offset=${offset}`,
      ),
    collection: (kind: 'shared' | 'recent' | 'favorites' | 'trash') => api.get<{ items: DriveNode[] }>(`/drive/${kind}`),
    search: (q: string) => api.get<{ items: DriveNode[] }>(`/drive/search?q=${encodeURIComponent(q)}`),
    usage: () =>
      api.get<{ used_bytes: number; quota_bytes: number | null; files_bytes: number; trash_bytes: number; media_bytes: number; documents_bytes: number; files: number; folders: number }>('/drive/usage'),
    largeFiles: () => api.get<{ items: DriveNode[] }>('/drive/large-files'),
    createFolder: (parent_id: string, name: string, color?: string) =>
      api.post<DriveNode>('/drive/folders', { parent_id, name, client_op_id: crypto.randomUUID(), ...(color ? { color } : {}) }),
    update: (id: string, body: { name?: string; parent_id?: string; version?: number; color?: string }) => api.patch<DriveNode>(`/drive/nodes/${id}`, body),
    trash: (id: string) => api.post<DriveNode>(`/drive/nodes/${id}/trash`),
    restore: (id: string) => api.post<DriveNode>(`/drive/nodes/${id}/restore`),
    remove: (id: string) => api.del(`/drive/nodes/${id}`),
    emptyTrash: () => api.post<{ deleted: number }>('/drive/trash/empty'),
    copy: (id: string, parent_id: string) => api.post<DriveNode>(`/drive/nodes/${id}/copy`, { parent_id }),
    favorite: (id: string, on: boolean) => (on ? api.put(`/drive/nodes/${id}/favorite`) : api.del(`/drive/nodes/${id}/favorite`)),
    versions: (id: string) => api.get<{ versions: DriveVersion[] }>(`/drive/nodes/${id}/versions`),
    activity: (id: string) => api.get<{ activity: { type: string; at: string; by: string | null }[] }>(`/drive/nodes/${id}/activity`),
    restoreVersion: (id: string, vid: string) => api.post<DriveNode>(`/drive/nodes/${id}/versions/${vid}/restore`),
    grants: (id: string) => api.get<{ grants: DriveGrant[] }>(`/drive/nodes/${id}/grants`),
    share: (id: string, email: string, role: string) => api.post<{ grants: DriveGrant[] }>(`/drive/nodes/${id}/grants`, { email, role }),
    unshare: (id: string, gid: string) => api.del<{ grants: DriveGrant[] }>(`/drive/nodes/${id}/grants/${gid}`),
    link: (id: string, attachment: boolean, version_id?: string) =>
      api.post<{ url: string }>(`/drive/nodes/${id}/download`, version_id ? { attachment, version_id } : { attachment }),
    contentUrl: (id: string) => `/api/cloudy/v1/drive/nodes/${id}/content`,
    // A ZIP of files and folders (folders with everything below them).
    archive: (ids: string[]) => api.post<ArchiveLink>('/drive/archive', { ids }),
    scanNames: (folder?: string) => api.get<{ suggestions: ScanNameSuggestion[] }>(`/drive/scan-names${folder ? `?folder=${folder}` : ''}`),
    applyScanName: (id: string, name?: string) => api.post<{ node: DriveNode; previous: string }>(`/drive/scan-names/${id}/apply`, name ? { name } : {}),
    undoScanName: (id: string) => api.post<{ node: DriveNode }>(`/drive/scan-names/${id}/undo`, {}),
    dismissScanName: (id: string) => api.post(`/drive/scan-names/${id}/dismiss`, {}),
    scanNaming: () => api.get<ScanNaming>('/drive/scan-naming'),
    saveScanNaming: (body: Partial<ScanNaming>) => api.put<ScanNaming>('/drive/scan-naming', body),
  }
}

// Starts a browser download of a file (the server sends Content-Disposition: attachment).
export async function downloadNode(drive: ReturnType<typeof useDrive>, id: string, versionId?: string) {
  const { url } = await drive.link(id, true, versionId)
  startDownload(url)
}
