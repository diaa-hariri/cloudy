export type AppId = 'lens' | 'drive'
export type Theme = 'system' | 'light' | 'dark'
export type StartApp = 'launcher' | AppId

export interface Session {
  authenticated: true
  user: { id: string; email: string; full_name: string; language: string | null; time_zone: string | null }
  apps: Record<AppId, boolean>
  admin: boolean
  two_factor: boolean
  session: { device_id: string; authenticated_at: string; expires_at: string; idle_timeout_seconds: number }
  realtime?: { path: string; namespace: string }
}

export type NotificationCategory = 'transfers' | 'sharing' | 'memories' | 'processing' | 'storage' | 'security' | 'system'

export interface CloudyNotification {
  id: string
  kind: string
  category: NotificationCategory
  app: 'cloudy' | 'lens' | 'drive'
  title: string
  body: string
  params: Record<string, string | number>
  link: string | null
  count: number
  read: boolean
  created_at: string
  updated_at: string
}

export interface Activity {
  server_time: string
  storage_ready: boolean
  counters: Record<string, number>
}

export interface Account {
  id: string
  email: string
  full_name: string
  preferences: { language: string | null; time_zone: string | null; theme: Theme; start_app: StartApp; hover_video: boolean; hover_live: boolean }
  two_factor: boolean
  apps: Record<AppId, boolean>
  admin: boolean
}

export interface LensCounts {
  photos: number
  favorites: number
  archive: number
  trash: number
  located: number
  people: number
  albums: number
  to_review: number
  photos_bytes: number
  videos_bytes: number
  trash_bytes: number
}

export interface DriveCounts {
  items: number
  folders: number
  favorites: number
  trash: number
}

export interface AppStatus {
  app: AppId
  ready: boolean
  blocked_by: 'app_not_built' | 'storage' | null
  storage_ready: boolean
}

export interface Device {
  id: string
  name: string
  kind: 'browser' | 'mobile' | 'desktop' | 'cli'
  platform: string | null
  status: string
  current: boolean
  signed_in: boolean
  created_at: string
  last_seen_at: string | null
  last_ip: string | null
  revoked_at: string | null
}

export interface Usage {
  quota_bytes: number | null
  used_bytes: number
  reserved_bytes: number
  /** Stored bytes per app, each file once: an app's share includes its trash (`trash`); a file in both apps
   *  counts for the one using it outside the trash, Lens first; `other` waits for garbage collection.
   *  `kinds` splits what is outside the trash by type. The parts add up to `used_bytes`. */
  by_app: {
    lens: number
    drive: number
    other: number
    trash?: { lens: number; drive: number }
    kinds?: { lens: { photos: number; videos: number }; drive: { documents: number; media: number } }
  }
  /** Garbage collection. `bytes`/`files`/`freed_by`: files deleted before the current policy (or by an account
   *  deletion), still counted until collected. `releasing_*`: permanently deleted files being removed from
   *  the disk, no longer counted (D-150); `failed_files` had a failed attempt and are retried. */
  cleanup?: {
    bytes: number
    files: number
    freed_by: string | null
    releasing_bytes?: number
    releasing_files?: number
    failed_files?: number
    error?: string | null
  }
  /** The server disk (free and total bytes) while storage is ready. */
  disk?: { free_bytes: number | null; total_bytes: number | null } | null
  storage: { configured: boolean; ready: boolean; writable: boolean; reason: string | null }
}

export interface NavItem {
  label: string
  icon: string
  to: string
  exact?: boolean
  /** Other path prefixes that count as this item (Drive's folders belong to My Drive, design 42). */
  also?: string[]
  badge?: string | number
  /** The badge asks for attention (Lens Utilities, design 10). */
  alert?: boolean
  /** Overline of the sidebar group the item starts (items without one continue the current group). */
  section?: string
  /** Shorter label for the phone tab bar. */
  short?: string
}

/** The four spaces of the shell: each has its own sidebar, search and accent. */
export type Space = 'home' | 'lens' | 'drive' | 'admin'

export interface AdminUser {
  id: string
  email: string
  full_name: string
  enabled: boolean
  protected: boolean
  apps: Record<AppId, boolean>
  admin: boolean
  two_factor: boolean
  email_verified: boolean
  created_via: string
  created_at: string
  last_active_at: string | null
  quota_bytes: number
  used_bytes: number
  /** Scheduled deletion (disabled until then; an administrator can cancel). */
  deletion_due_at?: string | null
}

export interface Invitation {
  id: string
  email: string
  status: 'pending' | 'accepted' | 'revoked' | 'expired'
  apps: Record<AppId, boolean>
  admin: boolean
  invited_by: string
  created_at: string
  expires_at: string
  accepted_at: string | null
  revoked_at: string | null
}

export interface AuditEvent {
  id: string
  at: string
  event: string
  outcome: 'success' | 'failure' | 'denied'
  actor: string | null
  subject: string | null
  ip: string | null
  user_agent: string | null
  request_id: string | null
  details: Record<string, unknown>
}

export interface PlatformSettings {
  server_name: string
  registration_policy: 'invitation' | 'admin' | 'open'
  default_app_access: Record<AppId, boolean>
  invitation_ttl_hours: number
  verification_ttl_hours: number
  recovery_ttl_minutes: number
  session_idle_hours: number
  session_max_age_days: number
  login_max_failures: number
  login_lockout_minutes: number
  min_password_length: number
  min_password_score: number
  audit_retention_days: number
  admin_two_factor_required: boolean
  share_links_enabled: boolean
  share_link_max_days: number
  // `root` may be null; every other key is a number.
  storage: Record<string, number | string | undefined>
}

export interface AdminStorage {
  volume: {
    ready: boolean
    writable: boolean
    reason: string | null
    free_bytes?: number
    total_bytes?: number
    floor_bytes?: number
    checked_at?: string
    storage_id?: string
  }
  blobs: Record<string, number>
  stored_bytes: number
  active_uploads: number
  reserved_bytes: number
}

export type DriveRole = 'viewer' | 'editor' | 'owner'

export interface DriveNode {
  id: string
  name: string
  kind: 'folder' | 'file'
  /** Folder colour token (design palette); null for files. */
  color?: 'ok' | 'info' | 'vio' | 'mem' | 'err' | 'gray' | null
  /** Items directly inside a folder (outside the trash); null for files. */
  items?: number | null
  /** Folder header: files inside (all levels) and their size. */
  content?: { files: number; bytes: number }
  parent_id: string | null
  size: number
  content_type: string | null
  content_version: number
  metadata_version: number
  sha256: string | null
  is_root: boolean
  trashed: boolean
  trashed_at: string | null
  favorite: boolean
  shared: boolean
  role: DriveRole
  owner: { email: string; name: string | null }
  updated_by: string | null
  updated_at: string
  created_at: string
  breadcrumbs?: { id: string; name: string; is_root: boolean }[]
  /** Folders above the item, in lists that mix folders (search, recent, starred, trash, largest files). */
  location?: { id: string; name: string; is_root: boolean }[]
  // Derived images (photos and videos), once Core's media worker has processed the file.
  thumb?: string | null
  preview?: string | null
  // Office documents: PDF rendition made on the server, and its state.
  doc?: string | null
  doc_status?: 'pending' | 'ready' | 'failed' | null
}

export interface DriveVersion {
  id: string
  number: number
  size: number
  sha256: string | null
  content_type: string | null
  created_by: string | null
  created_at: string
  current: boolean
}

export interface DriveGrant {
  id: string
  email: string
  name: string | null
  role: 'viewer' | 'editor'
  created_at: string
}

export type LensView = 'timeline' | 'favorites' | 'archive' | 'trash' | 'album' | 'person' | 'locked' | 'partner'
// Locked folder (design 34, 35): the count is given only once it is unlocked in this session.
export type LensLockedStatus = { configured: boolean; pin_length: number | null; unlocked: boolean; count: number | null }
// Partner sharing (design 36): one library shared with one account.
export type LensPartner = { id: string; email: string; name: string; since: string }
export type LensPartners = { shared_by_me: LensPartner[]; shared_with_me: LensPartner[] }

export interface LensAsset {
  id: string
  kind: 'photo' | 'video'
  filename: string
  content_type: string
  size: number
  taken_at: string
  width: number
  height: number
  duration: number
  favorite: boolean
  archived: boolean
  trashed: boolean
  trashed_at: string | null
  processing: 'pending' | 'ready' | 'failed'
  thumb: string | null
  tile?: string | null // gallery thumbnail in the picture's own proportions (480 px high)
  thumbhash?: string | null // ThumbHash of the tile (base64): the placeholder painted until it arrives
  preview: string | null
  live: boolean // Live Photo: has a motion part
  mine: boolean // false for other members' items in a shared album
  motion?: string | null // hover preview (small silent MP4) of a video or a Live Photo's motion
  stack?: LensStackSummary | null // the owner's stack this item belongs to
  place?: string | null // where it was taken (the owner's items only)
}

export interface LensStackSummary {
  id: string
  count: number
  cover: string
}

export interface LensStack {
  id: string
  cover: string
  count: number
  items: LensAsset[]
}

// Duplicate review
export type LensDupLevel = 'duplicate' | 'similar'
export type LensDupMatch = 'self' | 'exact' | 'identical' | 'near' | 'similar' | null
export type LensDupReason = 'resolution' | 'original' | 'live' | 'format' | 'quality' | 'metadata' | 'relations' | 'size' | 'equal'

export interface LensDupGroupSummary {
  id: string
  level: LensDupLevel
  state: 'open' | 'skipped'
  count: number
  taken_at: string
  thumbs: (string | null)[]
  kinds: ('photo' | 'video')[]
  keep: string[]
  trash_count: number
  reclaimable: number
}

export interface LensDupOverview {
  groups: LensDupGroupSummary[]
  counts: Record<string, number> // "level:state"
  pending: number
  enabled: boolean
}

export interface LensDupItem extends LensAsset {
  source: string | null
  sha256: string | null
  uploaded_at: string
  taken_source: 'metadata' | 'file' | 'upload'
  taken_offset: string | null
  camera: { make: string | null; model: string | null; lens: string | null }
  exif: Record<string, string | number>
  exif_ready: boolean
  location: { latitude: number; longitude: number; place: { name: string; region: string | null; country: string } | null; source: string | null } | null
  origin: 'camera' | 'edited' | 'export'
  software: string | null
  format: string
  albums: { id: string; title: string; own: boolean; shared: boolean }[]
  people: { id: string; name: string }[]
  faces: number
  links: number
  motion_size: number
  frees: number
  similarity: { distance: number | null; pixels: number | null; match: LensDupMatch }
  recommended: boolean
  reasons: LensDupReason[]
}

export interface LensDupDetail {
  id: string
  level: LensDupLevel
  state: 'open' | 'skipped'
  items: LensDupItem[]
  recommended: string[]
  total: number
}

export interface LensDupMerge {
  albums: { id: string; title: string; own: boolean; shared: boolean; allowed: boolean }[]
  favorite: boolean
  location: { from: string; latitude: number; longitude: number; place: { name: string; region: string | null; country: string } | null } | null
  people: { face: string; person: string; name: string }[]
  unmatched_people: { person: string; name: string }[]
  conflicts: ({ field: 'location'; options: { from: string; latitude: number; longitude: number; place: { name: string; region: string | null; country: string } | null }[] } | { field: 'person'; name: string; kept: string })[]
  links: number
  album_covers: string[]
}

export interface LensDupPreview {
  keep: number
  trash: number
  motion_parts: number
  frees: number
  merge: LensDupMerge | null
}

export interface LensDupResult {
  undo: string
  kept: number
  trashed: number
  stacked: boolean
  merged: { albums: number; favorite: boolean; location: boolean; people: number; conflicts: unknown[] } | Record<string, never>
}

export interface LensUtilities {
  duplicates: number
  similar: number
  items: number
  bytes: number
  unlocated: number
  unassigned_faces: number
  processing: { media: number; faces: number; search: number; duplicates: number }
  samples: Record<'duplicate' | 'similar' | 'large' | 'unlocated' | 'faces', string[]> // thumbnail URLs
}

export interface LensLargeFiles {
  items: (LensAsset & { total_size: number })[]
  more: boolean
  count: number
  bytes: number
}

export interface AdminDuplicates {
  settings: { enabled: boolean; identical_pixels: number; near_pixels: number; copy_distance: number; edit_distance: number; similar_distance: number; similar_seconds: number }
  groups: Record<string, number>
  pairs: Record<string, number>
  pending: number
  examined: number
  dismissed: number
}

export interface LensAssetDetail extends LensAsset {
  description?: string | null
  folder?: string | null
  text?: { lines: { text: string; box: number[] }[] } | null
  metadata: {
    camera_make: string | null
    camera_model: string | null
    lens_model: string | null
    latitude: number | null
    longitude: number | null
    location_source: 'file' | 'manual' | 'removed' | null
    file_location: boolean
    taken_offset: string | null
    date_source: 'metadata' | 'file' | 'upload'
    place: { name: string; region: string | null; country: string } | null
  }
  albums: { id: string; title: string }[]
  uploaded_at: string
  playback: 'original' | 'pending' | 'processing' | 'ready' | 'failed' | 'skipped' | null
  play: string | null
  live_video: string | null
  owner_name: string | null
}

export interface LensAlbum {
  id: string
  title: string
  count: number
  earliest: string | null
  latest: string | null
  updated_at: string
  cover: LensAsset | null
  role: 'owner' | 'contributor' | 'viewer'
  owner_name: string | null
  shared_with: number
  shared_names?: string[] // the owner's view: the first two people it is shared with
}

export interface LensShare {
  email: string
  name: string
  role: 'viewer' | 'contributor'
}

export interface LensMemory {
  year: number
  years_ago: number
  items: LensAsset[]
}

export interface LensNamedPlace {
  name: string
  region: string | null
  country: string
  count: number
  latitude: number
  longitude: number
}

export type LensSearchMode = 'context' | 'filename' | 'description' | 'path' | 'ocr' | 'metadata'

export interface LensSearchPage {
  items: LensAsset[]
  next: string | null
  mode: 'smart' | 'context' | 'filename' | 'description' | 'path' | 'ocr' | 'metadata' | 'filters'
  /** Why context search could not run (no results are given instead of another kind of search). */
  smart?: 'not_indexed' | 'unavailable' | 'disabled'
  /** Items not searchable in this mode yet (context: not embedded; ocr: not read). */
  pending?: number
  /** Number of results (structured searches, first page). */
  total?: number
  suggestions?: { people: { id: string; label: string }[]; places: { name: string; country: string | null; count: number }[] }
}

/** The search filter contract (server: cloudy_lens/discover.py), as URL query values. */
export interface LensSearchFilters {
  q?: string
  mode?: LensSearchMode
  sort?: 'relevance' | 'newest' | 'oldest' | 'added'
  people?: string // comma-separated ids
  people_match?: 'any' | 'all'
  country?: string // ISO code, or '-' for unknown
  region?: string
  city?: string
  location?: 'with' | 'without'
  bbox?: string
  from?: string
  to?: string
  added_from?: string
  added_to?: string
  kind?: 'photo' | 'video' | 'live'
  make?: string
  model?: string
  lens?: string
  favorite?: '1'
  archive?: 'include' | 'only'
  album?: string
  no_album?: '1'
}

export interface LensSearchOptions {
  people: { id: string; name: string; thumb: string | null; assets: number }[]
  places: { country: string; region: string; name: string; count: number }[]
  cameras: { make: string; model: string; count: number }[]
  lenses: { lens: string; count: number }[]
  albums: { id: string; title: string }[]
  modes: Record<'context' | 'filename' | 'description' | 'path' | 'ocr', boolean>
  media: { videos: boolean; live: boolean }
  dates: { first: string | null; last: string | null }
}

export interface LensPlaceCard {
  key: string
  name: string
  region: string
  country: string
  count: number
  thumb: string | null
  tile: string | null
}

export interface LensExplore {
  people: { id: string; name: string; thumb: string | null; assets: number; favorite: boolean }[]
  places: LensPlaceCard[]
  recent: LensAsset[]
}

export interface LensBucket {
  month: string
  count: number
}

export type ShareTarget = 'drive_node' | 'lens_asset' | 'lens_album'

export interface ShareLink {
  id: string
  target_type: ShareTarget
  target_id: string
  title: string
  url: string | null
  expires_at: string | null
  password: boolean
  allow_download: boolean
  status: 'active' | 'expired' | 'revoked'
  created_at: string
  last_access_at: string | null
  visits: number
}


export interface LensPerson {
  id: string
  name: string
  hidden: boolean
  favorite: boolean
  birth_date: string | null
  faces: number
  assets: number
  thumb: string | null
  updated_at: string
}

export interface LensFacesStatus {
  enabled: boolean
  paused: boolean
  done: number
  pending: number
  failed: number
}

export interface LensFace {
  id: string
  asset: string
  person: string | null
  score: number
  manual: boolean
  thumb: string | null
  taken_at: string
}

export interface LensAssetFace {
  id: string
  box: [number, number, number, number]
  person: { id: string; name: string; hidden: boolean } | null
  manual: boolean
  thumb: string | null
}

export interface LensPeopleSuggestion {
  distance: number
  a: LensPerson
  b: LensPerson
}

// [id, latitude, longitude, taken (epoch s), place index, video 0|1]
export type LensMapPoint = [string, number, number, number, number, number]

export interface LensPlaces {
  points: LensMapPoint[]
  places: [string, string, string][] // name, region, country code ('' when unknown)
  counts: { total: number; located: number; unlocated: number; removed: number; corrected: number }
}

export interface LensPlaceCollections {
  countries: { country: string; count: number; thumb: string | null }[]
  cities: { name: string; region: string | null; country: string; count: number; latitude: number; longitude: number; latest: string; thumb: string | null }[]
}

export interface GeoPlace {
  id: number
  name: string
  region: string
  country: string
  latitude: number
  longitude: number
  population: number
}

export interface AdminClip {
  settings: { enabled: boolean; paused: boolean; max_distance: number; batch: number; threads: number; idle_unload: number }
  model: { name: string; architecture: string; languages: string; runtime: string; embedding: number; index: string; licence: string }
  states: Record<string, number>
  failed: { id: string; user: string; user_name: string; kind: string; error: string | null; attempts: number; modified: string }[]
  libraries: { user: string; user_name: string; done: number; total: number }[]
  index_bytes: number
  worker: { online: boolean; seen_at: number | null; rss?: number; peak_rss?: number; cpu_seconds?: number; assets?: number; failed?: number; avg_ms?: number | null; visual_loaded?: boolean; text_loaded?: boolean; queries?: number; query_avg_ms?: number | null; threads?: number; uptime?: number; version?: string }
  per_minute: number
}

export interface WorkerStatus {
  family: string
  worker: string
  lane: string
  version: string
  contract: number
  required: number
  current: number
  tasks: string[]
  missing: string[]
  status: 'compatible' | 'newer' | 'outdated'
  unsupported: number
  last_unsupported?: string
  age: number
}

export interface AdminFaces {
  settings: { enabled: boolean; paused: boolean; min_score: number; max_distance: number; min_faces: number; duplicate_distance: number; batch: number; threads: number; idle_unload: number }
  model: { name: string; detection: string; recognition: string; runtime: string; embedding: number; licence: string }
  states: Record<string, number>
  failed: { id: string; user: string; user_name: string; kind: string; error: string | null; attempts: number; modified: string }[]
  libraries: { user: string; user_name: string; done: number; total: number; faces: number; people: number }[]
  worker: { online: boolean; seen_at: number | null; rss?: number; peak_rss?: number; cpu_seconds?: number; assets?: number; faces?: number; failed?: number; avg_ms?: number | null; last_ms?: number; models_loaded?: boolean; threads?: number; uptime?: number; version?: string }
  per_minute: number
}

export interface AdminSystem {
  versions: Record<string, string>
  host: { cpus: number; load: number[]; memory: { total: number; available: number }; internal_disk: { total: number; free: number }; time: string }
  storage: { ready: boolean; total_bytes: number | null; free_bytes: number | null }
  database_bytes: number
  queues: Record<string, number | null>
  integrity: { checked: number; bytes: number; damaged: number; missing: number; seconds: number; started_at: string } | null
  backup: { configured: boolean; independent: boolean; note: string }
  media: { pending: number }
  transfer: { active_uploads: number; bytes_last_day: number }
}

/** Administration home (GET /admin/overview): measured figures only. */
export interface AdminOverview {
  uptime_seconds: number | null
  apps: { id: string; total: number; week: number }[]
  uploads: { date: string; count: number }[]
  services: {
    database: { ok: boolean; bytes: number }
    media: { ok: boolean }
    intelligence: Record<'faces' | 'clip' | 'ocr', boolean>
    storage: AdminStorage['volume']
    queue: { pending: number; failed: number }
  }
}
