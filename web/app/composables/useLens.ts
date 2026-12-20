import type { GeoPlace, LensExplore, LensPlaceCard, LensSearchOptions, LensUtilities, LensDupDetail, LensDupLevel, LensDupOverview, LensDupPreview, LensDupResult, LensLargeFiles, LensStack, LensAlbum, LensAsset, LensAssetDetail, LensAssetFace, LensBucket, LensFolder, LensFace, LensFacesStatus, LensMemory, LensPeopleSuggestion, LensPerson, LensReview, LensPlaceCollections, LensPlaces, LensSearchFilters, LensSearchPage, LensShare, LensView, LensLockedStatus, LensPartner, LensPartners, ShareLink } from '~/utils/types'
import type { ArchiveLink } from '~/utils/download'

export type LensAction = 'favorite' | 'unfavorite' | 'archive' | 'unarchive' | 'trash' | 'restore' | 'delete'

// Lens API calls and the shared "something changed, reload" signal.
export interface TrashStatus { deleting: boolean, remaining: number, total: number, in_trash: number }

export function useLens() {
  const api = useApi()
  const revision = useState('lens-revision', () => 0)
  const changed = () => revision.value++
  const subjects: Partial<Record<LensView, string>> = { person: 'person', day: 'day' }
  const scope = (view: LensView, album?: string | null) => `view=${view}` + (album ? `&${subjects[view] ?? 'album'}=${album}` : '')

  return {
    revision,
    changed,
    buckets: (view: LensView, album?: string | null) => api.get<{ buckets: LensBucket[] }>(`/lens/timeline?${scope(view, album)}`),
    // Folders: years ('' parent), the months of 'YYYY' or the days of 'YYYY-MM'.
    folders: (parent: string, order: 'desc' | 'asc' = 'desc') =>
      api.get<{ parent: string | null; folders: LensFolder[] }>(`/lens/folders${parent ? '/' + parent.split('-').join('/') : ''}?order=${order}`),
    month: (month: string, view: LensView, album?: string | null) =>
      api.get<{ month: string; items: LensAsset[] }>(`/lens/timeline/${month}?${scope(view, album)}`),
    asset: (id: string) => api.get<LensAssetDetail>(`/lens/assets/${id}`),
    update: (id: string, body: { favorite?: boolean; archived?: boolean; taken_at?: string; description?: string | null }) => api.patch<LensAssetDetail>(`/lens/assets/${id}`, body),
    // A ZIP of an album or a selection (Live Photos with their motion part).
    archive: (body: { ids?: string[]; album?: string }) => api.post<ArchiveLink>('/lens/archive', body),
    bulk: (ids: string[], action: LensAction) => api.post<{ changed: number }>('/lens/assets/bulk', { ids, action }),
    // Bounded requests (N-033): call again while `remaining` is above 0.
    emptyTrash: () => api.post<TrashStatus>('/lens/trash/empty', { background: true }),
    trashStatus: () => api.get<TrashStatus>('/lens/trash/status'),
    // Duplicate review and stacks
    duplicates: (level: LensDupLevel = 'duplicate') => api.get<LensDupOverview>(`/lens/duplicates?level=${level}`),
    duplicate: (id: string) => api.get<LensDupDetail>(`/lens/duplicates/${id}`),
    previewDuplicate: (id: string, keep: string[], trash: string[], location_from?: string | null) =>
      api.post<LensDupPreview>(`/lens/duplicates/${id}/preview`, { keep, trash, location_from: location_from ?? null }),
    resolveDuplicate: (id: string, body: { keep: string[]; trash: string[]; merge?: boolean; stack?: boolean; location_from?: string | null; trash_all?: boolean }) =>
      api.post<LensDupResult>(`/lens/duplicates/${id}/resolve`, body),
    duplicateState: (id: string, state: 'skipped' | 'open' | 'dismissed') => api.post<{ state?: string; undo?: string }>(`/lens/duplicates/${id}/state`, { state }),
    resolveDuplicates: (ids: string[], mode: 'recommended' | 'keep_all' | 'dismiss') =>
      api.post<{ resolved: number; kept: number; trashed: number; failed: { id: string; error: string }[]; undo: string | null }>('/lens/duplicates/bulk', { ids, mode }),
    undoDuplicates: (token: string) => api.post<{ restored: number; group: string | null }>('/lens/duplicates/undo', { token }),
    createStack: (ids: string[], cover?: string | null) => api.post<LensStack>('/lens/stacks', { ids, cover: cover ?? null }),
    stack: (id: string) => api.get<LensStack>(`/lens/stacks/${id}`),
    setStackCover: (id: string, cover: string) => api.patch<LensStack>(`/lens/stacks/${id}`, { cover }),
    removeFromStack: (id: string, ids: string[]) => api.post<{ stack: LensStack | null }>(`/lens/stacks/${id}/remove`, { ids }),
    unstack: (id: string) => api.del(`/lens/stacks/${id}`),
    utilities: () => api.get<LensUtilities>('/lens/utilities'),
    largeFiles: (kind?: 'photo' | 'video' | null, offset = 0) =>
      api.get<LensLargeFiles>(`/lens/large-files?offset=${offset}` + (kind ? `&kind=${kind}` : '')),
    albums: () => api.get<{ albums: LensAlbum[] }>('/lens/albums'),
    /** The pinned albums in their order (pin, unpin and reorder in one call; the account's preference). */
    pinAlbums: (albums: string[]) => api.put<{ albums: string[] }>('/lens/album-pins', { albums }),
    album: (id: string) => api.get<LensAlbum>(`/lens/albums/${id}`),
    createAlbum: (title: string, asset_ids: string[] = []) => api.post<LensAlbum>('/lens/albums', { title, asset_ids }),
    updateAlbum: (id: string, body: { title?: string; cover_asset?: string }) => api.patch<LensAlbum>(`/lens/albums/${id}`, body),
    deleteAlbum: (id: string) => api.del(`/lens/albums/${id}`),
    addToAlbum: (id: string, ids: string[]) => api.post<{ added: number }>(`/lens/albums/${id}/assets`, { ids }),
    removeFromAlbum: (id: string, ids: string[]) => api.post<{ removed: number }>(`/lens/albums/${id}/assets/remove`, { ids }),
    locked: () => api.get<LensLockedStatus>('/lens/locked'),
    setPin: (pin: string, password: string) => api.put<LensLockedStatus>('/lens/locked/pin', { pin, password }),
    unlock: (pin: string) => api.post<LensLockedStatus>('/lens/locked/unlock', { pin }),
    lock: () => api.post<LensLockedStatus>('/lens/locked/lock'),
    moveLocked: (ids: string[], locked: boolean) => api.post<{ changed: number }>('/lens/locked/move', { ids, locked }),
    deleteLocked: (ids: string[]) => api.post<{ deleted: number }>('/lens/locked/delete', { ids }),
    partners: () => api.get<LensPartners>('/lens/partners'),
    links: () => api.get<{ links: (ShareLink & { thumb: string | null })[] }>('/lens/links'),
    partner: (id: string) => api.get<LensPartner>(`/lens/partners/${id}`),
    addPartner: (email: string) => api.post<LensPartners>('/lens/partners', { email }),
    removePartner: (id: string) => api.del<LensPartners>(`/lens/partners/${id}`),
    shares: (id: string) => api.get<{ shares: LensShare[] }>(`/lens/albums/${id}/shares`),
    share: (id: string, email: string, role: LensShare['role']) => api.post<{ shares: LensShare[] }>(`/lens/albums/${id}/shares`, { email, role }),
    unshare: (id: string, email: string) => api.post(`/lens/albums/${id}/shares/remove`, { email }),
    // `next` is the previous page's cursor: a number (offset) for smart results, a date cursor otherwise.
    // `next` is the previous page's offset.
    search: (filters: LensSearchFilters, next?: string | null, signal?: AbortSignal) => {
      const q = new URLSearchParams(Object.entries({ ...filters, ...(next ? { offset: next } : {}) }).filter(([, v]) => v) as [string, string][])
      return api.get<LensSearchPage>(`/lens/search?${q}`, { signal })
    },
    searchOptions: () => api.get<LensSearchOptions>('/lens/search/options'),
    explore: () => api.get<LensExplore>('/lens/explore'),
    placesDirectory: () => api.get<{ places: LensPlaceCard[]; total: number }>('/lens/places/directory'),
    recent: (before?: string | null) => api.get<{ items: (LensAsset & { added_at: string })[]; next: string | null }>(`/lens/recent${before ? `?before=${encodeURIComponent(before)}` : ''}`),
    warmSearch: () => api.post<{ ready: boolean }>('/lens/search/warm', {}).catch(() => ({ ready: false })),
    places: () => api.get<LensPlaces>('/lens/places'),
    placeCollections: () => api.get<LensPlaceCollections>('/lens/places/collections'),
    views: (ids: string[]) => api.post<{ items: LensAsset[] }>('/lens/assets/views', { ids }),
    searchPlaces: (q: string) => api.get<{ places: GeoPlace[] }>(`/lens/places/search?q=${encodeURIComponent(q)}`),
    setLocation: (ids: string[], body: { mode: 'set' | 'remove' | 'reset'; latitude?: number; longitude?: number; place?: number }) =>
      api.post<{ changed: number }>('/lens/assets/location', { ids, ...body }),
    // People
    people: () => api.get<{ people: LensPerson[]; unassigned_faces: number; status: LensFacesStatus }>('/lens/people'),
    person: (id: string) => api.get<LensPerson>(`/lens/people/${id}`),
    updatePerson: (id: string, body: { name?: string | null; hidden?: boolean; favorite?: boolean; cover_face?: string; cover_auto?: boolean; birth_date?: string | null }) =>
      api.patch<LensPerson & { undo?: string }>(`/lens/people/${id}`, body), // undo: cover changes
    // Corrections from a person's photos: only this person's faces in them change, never the photos.
    // Check a person's group with the current recognition rule (the user's request); Undo with the run.
    // Group check (the user's request, never automatic): runs in the background; follow it with reviewStatus.
    reviewPerson: (id: string) => api.post<LensReview>(`/lens/people/${id}/review`, {}),
    reviewStatus: (id: string) => api.get<LensReview>(`/lens/people/${id}/review`),
    undoReview: (run: string) => api.post<{ restored: number }>('/lens/people/review/undo', { run }),
    dismissReview: (run: string) => api.post('/lens/people/review/dismiss', { run }),
    correctPerson: (id: string, body: { ids: string[]; action: 'remove' | 'move' | 'new' | 'cover'; target?: string; name?: string }) =>
      api.post<{ changed: number; assets?: number; undo?: string; person: LensPerson | null; source?: LensPerson | null }>(`/lens/people/${id}/correct`, body),
    mergePeople: (id: string, ids: string[]) => api.post<LensPerson & { undo?: string }>(`/lens/people/${id}/merge`, { ids }),
    notSame: (id: string, other: string) => api.post(`/lens/people/${id}/not-same`, { other }),
    suggestions: () => api.get<{ suggestions: LensPeopleSuggestion[] }>('/lens/people/suggestions'),
    searchPeople: (q: string) => api.get<{ people: LensPerson[] }>(`/lens/people/search?q=${encodeURIComponent(q)}`),
    personFaces: (id: string | 'unassigned', offset = 0) => api.get<{ faces: LensFace[]; more: boolean }>(`/lens/people/${id}/faces?offset=${offset}`),
    assetFaces: (id: string) => api.get<{ faces: LensAssetFace[] }>(`/lens/assets/${id}/faces`),
    assignFaces: (faces: string[], target: { person?: string | null; name?: string | null }) =>
      api.post<{ person: LensPerson | null; changed: number; undo: string }>('/lens/faces/assign', { faces, ...target }),
    addFace: (assetId: string, box: [number, number, number, number], target: { person?: string | null; name?: string | null }) =>
      api.post<{ face: LensAssetFace; undo: string }>(`/lens/assets/${assetId}/faces`, { box, ...target }),
    rejectFaces: (faces: string[]) => api.post<{ changed: number; undo: string }>('/lens/faces/reject', { faces }),
    undoFaces: (token: string) => api.post<{ restored: number }>('/lens/faces/undo', { token }),
    rescanFaces: (ids: string[]) => api.post<{ count: number }>('/lens/faces/rescan', { ids }),
    memories: () => api.get<{ memories: LensMemory[] }>('/lens/memories'),
    // The original route redirects to a fresh single-purpose link (inline, or a download).
    originalUrl: (id: string, download = false) => `/api/cloudy/v1/lens/assets/${id}/original` + (download ? '?download=1' : ''),
  }
}
