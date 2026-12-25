import type { LinkedDocument } from '~/utils/scanprefill'
/** Apps of the registry (D-189). Lens and Drive exist everywhere; the others only where installed. */
export type AppId = 'lens' | 'drive' | 'basket' | 'agenda' | 'tempo' | 'flow'
export type CoreAppId = 'lens' | 'drive'
export const APP_ORDER: AppId[] = ['lens', 'drive', 'basket', 'agenda', 'tempo', 'flow']
/** Per app: usable by this person (`apps`) or turned on for the server (`app_states`). Absent: not installed. */
export type AppsMap = Partial<Record<AppId, boolean>>
export type Theme = 'system' | 'light' | 'dark'
export type StartApp = 'launcher' | CoreAppId

export interface Session {
  authenticated: true
  user: { id: string; email: string; full_name: string; language: string | null; time_zone: string | null }
  apps: AppsMap
  /** D-189: the app is on for this server (absent from servers before apps_v1). */
  app_states?: AppsMap
  admin: boolean
  two_factor: boolean
  session: { device_id: string; authenticated_at: string; expires_at: string; idle_timeout_seconds: number }
  realtime?: { path: string; namespace: string }
  /** Show what people wrote in the interface language (D-216). */
  translate?: boolean
}

/** The server's translations of one text (D-216): `lang` is what it was written in; a missing language was not reliable. */
export interface TextTranslation { lang: string | null; state: 'pending' | 'done' | 'failed'; text: Partial<Record<string, string>>; manual?: string[] }
/** A record whose texts may come with translations, by field. */
export interface Translatable { i18n?: Record<string, TextTranslation> }

export type NotificationCategory = 'transfers' | 'sharing' | 'memories' | 'processing' | 'storage' | 'security' | 'system' | 'lists' | 'appointments' | 'reminders'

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
  /** Items the server could not process (never work in progress); absent on older servers. */
  problems?: Record<string, number>
}

export interface Account {
  id: string
  email: string
  full_name: string
  preferences: { language: string | null; time_zone: string | null; theme: Theme; start_app: StartApp; hover_video: boolean; hover_live: boolean; translate?: boolean }
  /** This server translates what people write (D-216). */
  translation?: boolean
  two_factor: boolean
  apps: AppsMap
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
    /** Files of Flow's conversations; absent on older servers. */
    flow?: number
    other: number
    trash?: { lens: number; drive: number }
    kinds?: { lens: { photos: number; videos: number }; drive: { documents: number; media: number } }
    /** The split could not be computed in time (all figures 0): show none (D-166). */
    unavailable?: boolean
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
  /** Storage summary v2 (feature `storage_summary_v2`); absent on older servers. */
  summary?: StorageSummary
}

export interface StorageSummary {
  version: 2
  account: {
    /** Stored bytes, each file once (what the quota counts). */
    used_bytes: number
    reserved_bytes: number
    quota_bytes: number | null
    /** What the account can still add: the smaller of the quota's room and the server's room. */
    available_bytes: number
    limited_by: 'quota' | 'server'
    storage_writable: boolean
    /** Items added up before deduplication, and what storing duplicates once saves; null when not computed. */
    logical_bytes: number | null
    saved_bytes: number | null
    apps: Record<'lens' | 'drive' | 'flow', { stored_bytes: number; logical_bytes: number | null; trash_bytes: number }>
    other_bytes: number
    split_available: boolean
  }
  /** Administrators only. */
  server?: ServerStorage
}

export interface ServerVolume {
  id: string
  role: 'primary'
  ready: boolean
  writable: boolean
  total_bytes: number | null
  /** Null when the transfer service does not report them (older version). */
  used_bytes: number | null
  fs_reserved_bytes: number | null
  available_bytes: number | null
  floor_bytes: number
  uploads_reserved_bytes: number
  originals_bytes: number
  other_bytes: number | null
}

export interface ServerStorage {
  volumes: ServerVolume[]
  backup_disk: { configured: boolean; counted_as_space: boolean }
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
  /** Overrides the path match: pages that switch views with a query (Basket's lists, Agenda's views). */
  current?: boolean
  /** Overline of the sidebar group the item starts (items without one continue the current group). */
  section?: string
  /** Shorter label for the phone tab bar. */
  short?: string
}

/** The four spaces of the shell: each has its own sidebar, search and accent. */
export type Space = 'home' | 'admin' | AppId

export interface AdminUser {
  id: string
  email: string
  full_name: string
  enabled: boolean
  protected: boolean
  apps: AppsMap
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
  apps: AppsMap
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
  default_app_access: Record<CoreAppId, boolean>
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
  server?: ServerStorage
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
  /** The file's own times (D-176): from the device or the original source, kept on copies and moves. */
  file_modified_at?: string | null
  file_created_at?: string | null
  /** How the file arrived: scan, upload, sync, share or import (D-174, D-176). */
  source_kind?: string | null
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

export type LensView = 'timeline' | 'favorites' | 'archive' | 'trash' | 'album' | 'person' | 'locked' | 'partner' | 'day'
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

export type VideoSourceChoice = 'instagram' | 'whatsapp' | 'tiktok' | 'facebook' | 'youtube' | 'snapchat' | 'social' | 'camera' | 'download' | 'unknown'
export type SourceLevel = 'confirmed' | 'high' | 'probable' | 'unknown'
export interface LensVideoSource {
  origin: Exclude<VideoSourceChoice, 'whatsapp' | 'unknown'> | null
  via: string | null
  level: SourceLevel
  by: 'auto' | 'person'
  why: string[]
}

export interface OrganizerRun {
  id: string; user: string; scope: 'all' | 'album' | 'unclassified' | 'uncertain'; category: string | null; kind: 'photo' | 'video' | null; recreate: boolean
  state: 'running' | 'paused' | 'done' | 'cancelled'; waiting: string | null
  total: number; done: number; failed: number; left: number
  changes: { added?: Record<string, number>; removed?: Record<string, number>; held?: number }
  started: string; finished: string | null
}
interface OrganizerCounts { total: number; evaluated: number; levels: Record<SourceLevel, number>; unclassified: number; uncertain: number; last: string | null }
export interface AdminOrganizer {
  accounts: { id: string; name: string }[]
  user: string | null
  run: OrganizerRun | null
  last: OrganizerRun | null
  albums: { key: string; kind: 'photo' | 'video' | null; state: 'none' | 'deleted' | 'there'; items: number }[]
  photos: OrganizerCounts | null
  videos: (OrganizerCounts & { origins: Record<string, number>; whatsapp: number; unknown: number; answered: number; looking: number; unread: number }) | null
}

export interface LensAssetDetail extends LensAsset {
  video_source?: LensVideoSource | null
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
    place: { key?: string; name: string; region: string | null; country: string; original_name?: string; original_region?: string } | null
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
  synced_from?: { device_album: string; label: string; state: 'active' | 'gone'; synced_at: string | null; applying: boolean }[]
  /** The iOS smart collection it follows (D-196), by stable type: favorites, videos, screenshots… */
  smart?: string | null
  /** Its place among the person's pinned albums (0 first), null when not pinned (D-196). */
  pinned?: number | null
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
  suggestions?: { people: { id: string; label: string }[]; places: { name: string; region: string | null; country: string | null; count: number; original_name?: string; original_region?: string }[] }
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
  // name and region: stored names (filter values); label and region_label: shown, in the interface language
  places: { country: string; region: string; name: string; count: number; label: string; region_label: string }[]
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
  original_name?: string
  original_region?: string
  count: number
  thumb: string | null
  tile: string | null
}

export interface LensExplore {
  people: { id: string; name: string; thumb: string | null; assets: number; favorite: boolean }[]
  places: LensPlaceCard[]
  recent: LensAsset[]
}

// Folders: a year (YYYY), month (YYYY-MM) or day (YYYY-MM-DD) of capture with its count and cover.
export interface LensFolder {
  folder: string
  count: number
  cover: LensAsset | null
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
  // 'manual': the picture the user chose (kept until reset); 'auto': the best-rated face.
  cover?: 'manual' | 'auto'
  updated_at: string
}

// A person's group check (background job): progress while active, then the result and Undo.
export interface LensReview {
  run?: string
  state: 'queued' | 'computing' | 'applying' | 'finishing' | 'done' | 'failed' | 'undone' | null
  active: boolean
  done?: number
  total?: number
  result?: { split: boolean; moved: number; unassigned: number; people: number } | null
  error?: string | null
  seen?: boolean
  undo?: boolean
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
  // Shown name, region, country code ('' when unknown), stable key ("CC|region|name" of the stored names)
  places: [string, string, string, string][]
  counts: { total: number; located: number; unlocated: number; removed: number; corrected: number }
}

export interface LensPlaceCollections {
  countries: { country: string; count: number; thumb: string | null }[]
  cities: { key: string; name: string; region: string | null; country: string; original_name?: string; original_region?: string; count: number; latitude: number; longitude: number; latest: string; thumb: string | null }[]
}

export interface GeoPlace {
  id: number
  name: string
  region: string
  country: string
  original_name?: string
  original_region?: string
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

/** An integrated eSCL scanner (D-178), as Administration › Scanners shows it. */
export interface ScannerStatus {
  version?: string
  scanner?: string | null
  feeder?: string | null
  armed?: boolean | null
  identity?: string | null
  scanning?: boolean
  pending?: number
  hold?: number
  incomplete?: number
  verified?: number
  last_scan_at?: string | null
  last_error?: string | null
  /** Feeds that held only separator sheets, kept until filed (D-200). */
  separators?: number
  /** The latest feeds read for separator sheets (D-200): outcome and counts only. */
  batches?: ScannerBatch[]
  /** Whether the device advertises native duplex in its feeder (D-202: reported, not used). */
  adf_duplex?: boolean | null
  /** The latest manual duplex sessions (D-202): states and counts only. */
  duplex?: ScannerDuplexSession[]
  duplex_waiting?: number
  duplex_recovery?: number
}
/** A manual duplex session (D-202). */
export interface ScannerDuplexSession {
  id: string
  state: 'waiting' | 'scanning_back' | 'validating' | 'merging' | 'completed' | 'recovery' | 'filed' | 'discarded'
  reason: string | null
  front_pages: number
  back_pages: number | null
  at: string
  remaining: number | null
  order: 'reversed' | 'same'
  rotation: 0 | 180
  cal_ok: boolean | null
  cal_order: 'reversed' | 'same' | null
  cal_rotation: 0 | 180 | null
  mergeable: boolean
}
/** One feed read for separator sheets (D-200). */
export interface ScannerBatch {
  id: string
  outcome: 'split' | 'none' | 'unclear' | 'failed' | 'separators_only' | 'manual'
  at: string | null
  pages: number | null
  parts?: number | null
  separators?: number | null
}
export interface Scanner {
  id: string
  label: string
  address: string
  device_uuid: string
  make_model: string | null
  account: string
  folder: string
  resolution: number
  color_mode: 'RGB24' | 'Grayscale8'
  ocr_languages: string
  naming: 'account' | 'off'
  /** Separator sheets divide a feed into documents (D-200); off by default. */
  separation: boolean
  /** Manual duplex with the QR control sheet (D-202); off by default. */
  duplex: boolean
  duplex_order: 'reversed' | 'same'
  duplex_rotation: 0 | 180
  duplex_wait: number
  state: 'active' | 'paused' | 'disabled'
  paused_until: string | null
  worker_online: boolean
  status: ScannerStatus | null
  status_at: string | null
  created: string
}
/** The scanner integration (D-188): the administrator's switch and the health of its two services. */
export interface ScannerService {
  enabled: boolean
  changed_by: string | null
  changed_at: string | null
  worker: { online: boolean; version: string | null; seen_at: string | null }
  ocr: { online: boolean }
}
/** What a probe of an address (or a discovery) found about a device. */
export interface ScannerDevice {
  address: string
  uuid: string
  make_model: string
  feeder: boolean
  duplex: boolean
  resolutions: number[]
  color_modes: string[]
  tls_sha256: string | null
}
export interface ScannerTask {
  id: string
  kind: 'discover' | 'probe' | 'test' | 'file_whole' | 'duplex_file' | 'duplex_merge' | 'duplex_discard'
  state: 'pending' | 'running' | 'done' | 'failed'
  result: Record<string, unknown> | null
}

/** GET apps: the launcher, and Settings > Applications for members (D-189). */
export interface LauncherApps {
  apps: { id: AppId; name: string; path: string; enabled: boolean; on?: boolean }[]
  admins?: string[]
}

/** GET admin/apps (D-189). */
export interface AdminApp {
  id: AppId
  name: string
  path: string
  enabled: boolean
  changed_by: string | null
  changed_at: string | null
  members: number
  items: number | null
}

// --- Basket, Agenda, Tempo (D-190) -------------------------------------------------------------------------
export interface Person { id: string; name: string; initials: string; me?: boolean }
// An account the shared recipient picker offers (D-193).
export interface Recipient extends Person { email: string }
export type ShareRole = 'viewer' | 'editor'
export interface Member extends Person { role: ShareRole }
export type ItemRole = 'owner' | ShareRole

export interface BasketList extends Translatable {
  id: string
  name: string
  role: ItemRole
  owner: Person | null
  members: Member[]
  remaining: number
  purchased: number
  shopping: { person: Person | null; since: string } | null
  updated_at: string
  seq: number
}
export interface BasketItem extends Translatable {
  id: string
  name: string
  quantity: number | null
  unit: 'g' | 'kg' | 'l' | 'cl' | 'ml' | 'pc' | null
  note: string | null
  purchased: boolean
  purchased_by: Person | null
  purchased_at: string | null
  added_by: Person | null
  created_at: string
  updated_at: string
  seq: number
  deleted: false
  /** Client state of a change not yet confirmed by the server. */
  state?: 'pending' | 'failed'
}
export type BasketItemOrTombstone = BasketItem | { id: string; deleted: true; seq: number }
export interface BasketDetail { list: BasketList; items: BasketItemOrTombstone[]; full: boolean; seq: number }

export interface AgendaEvent extends Translatable {
  id: string
  title: string
  location: string | null
  notes: string | null
  all_day: boolean
  start_at: string
  end_at: string
  start_local: string
  end_local: string
  start_date: string | null
  end_date: string | null
  time_zone: string
  reminders: number[]
  role: ItemRole
  owner: Person | null
  people: Member[]
  updated_at: string
  seq: number
  /** Smart Scan (D-192): saved before it was complete; no day or time yet (start fields null), no reminders. */
  draft?: boolean
  /** A Drive document linked to it, as this viewer can see it. */
  document?: LinkedDocument | null
  /** Seen only through the administrators' view (D-201): read-only, not shared with this person. */
  admin_view?: boolean
}
export interface AgendaConflict extends Translatable { id: string; title: string | null; start_at: string; end_at: string }

export interface TempoDone { occurrence: string; status: 'done' | 'paid'; at: string; by: Person | null }
export interface TempoItem extends Translatable {
  id: string
  title: string
  notes: string | null
  amount: number | null
  currency: string | null
  /** Null for a draft without a date yet (D-192). */
  anchor: string | null
  repeat: { freq: 'daily' | 'weekly' | 'monthly' | 'yearly'; interval: number; until: string | null } | null
  occurrence: string | null
  due: string | null
  snoozed: boolean
  days_left: number | null
  finished: boolean
  last: TempoDone | null
  remind_days: number[]
  remind_time: string
  time_zone: string
  role: ItemRole
  owner: Person | null
  people: Member[]
  updated_at: string
  seq: number
  history?: TempoDone[]
  draft?: boolean
  document?: LinkedDocument | null
}

// --- Flow (D-206) ----------------------------------------------------------------------------------------
export type FlowColor = 'orange' | 'blue' | 'violet' | 'teal' | 'yellow' | 'pink' | 'cyan' | 'slate'
export interface FlowTask extends Translatable {
  id: string
  /** Written by this person; otherwise given to them by `owner`. */
  mine: boolean
  owner: Person | null
  /** Who does it, the owner among them or not; nobody chosen: its owner. */
  assignees: Person[]
  /** In an open sprint this person does not see. */
  in_other_sprint: boolean
  title: string
  note: string | null
  project: string | null
  sprint: string | null
  scheduled_on: string | null
  /** The day the person put it in My Day by hand; never the task's date. */
  day_on: string | null
  priority: number
  /** Where the work stands ("done": completed), and the status a completed task returns to when it is reopened. */
  status: string
  open_status: string
  /** How much was written about it, and the number of the latest entry of its activity. */
  messages: number
  activity: number
  done_at: string | null
  created_at: string
  updated_at: string
  seq: number
  deleted: boolean
}
/** Without a name: one of the first six, named in the interface language. */
export interface FlowStatus extends Translatable { id: string; name: string | null; color: FlowColor }
export interface FlowFile {
  id: string
  filename: string
  content_type: string
  size: number
  width: number | null
  height: number | null
  thumb: string | null
  preview: string | null
  /** An office document's PDF rendition. */
  doc: string | null
  preparing: boolean
}
export interface FlowEntry extends Translatable {
  id: string
  kind: 'message' | 'status' | 'done' | 'reopened' | 'assigned' | 'unassigned'
  author: Person
  text: string | null
  at: string
  seq: number
  status: string | null
  status_name: string | null
  people: Person[]
  attachments: FlowFile[]
}
export interface FlowProject extends Translatable {
  id: string
  name: string
  color: FlowColor
  archived: boolean
  /** Its owner and members see all of it; somebody given one of its tasks only sees those. */
  access: 'full' | 'limited'
  mine: boolean
  /** This person changes it and its members. */
  manage: boolean
  owner: Person | null
  /** The owner first; empty while nobody was added. */
  members: Person[]
  created_at: string
  seq: number
  deleted: boolean
}
export interface FlowSprint extends Translatable {
  id: string
  /** Whose work it is, and who prepared it, when that is somebody else. */
  person: Person | null
  by: Person | null
  /** This person changes, starts and ends it. */
  manage: boolean
  number: number
  name: string | null
  starts_on: string
  ends_on: string
  time_zone: string
  ends_at: string
  state: 'draft' | 'active' | 'ended'
  closed_at: string | null
  closed_by: 'auto' | 'manual' | null
  total: number | null
  done: number | null
  seq: number
  deleted: boolean
}
/** An open sprint that keeps a project from being archived; `sprint` is null for one this person does not see. */
export interface FlowHolding { sprint: FlowSprint | null; person: Person | null; state: 'draft' | 'active'; tasks: number }
export interface FlowChanges { tasks: FlowTask[]; projects: FlowProject[]; sprints: FlowSprint[]; statuses: FlowStatus[]; full: boolean; seq: number }
export interface FlowResultTask extends Translatable { id: string; title: string; project_name: string | null; project_color: FlowColor | null; done: boolean; done_at: string | null; open: boolean }
export interface FlowResult { sprint: FlowSprint; tasks: FlowResultTask[] }
export interface FlowSummary { open: number; done: number; earlier: number }

// --- Translation (D-216) -----------------------------------------------------------------------------------
export interface AdminTranslation {
  settings: { enabled: boolean; paused: boolean; history: boolean; everyone: boolean; threads: number; idle_unload: number; daily: number }
  participants: number
  counts: Record<'pending' | 'processing' | 'done' | 'failed' | 'skipped', number>
  last_day: { done: number; average_ms: number | null; longest_ms: number | null }
  waiting_since: string | null
  errors: { error: string | null; count: number }[]
  worker: {
    seen: boolean; age: number | null; version?: string; engine?: string; model?: string; model_bytes?: number; model_ready?: boolean; loaded?: boolean
    waiting?: string | null; rss?: number; peak_rss?: number; available_memory?: number; load_ms?: number | null
  }
}
