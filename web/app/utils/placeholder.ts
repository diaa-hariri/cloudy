import { thumbHashToDataURL } from 'thumbhash'

// ThumbHash placeholders (Immich's choice, `thumbhash` by Evan Wallace, MIT): each Lens item carries the
// ~25-byte hash of its gallery tile; decoding it gives a 32 px PNG data URL, painted under the tile until
// the tile arrives. Decoded URLs are kept for the items scrolled past recently, so a tile scrolled back
// into view does not decode again; the cache is bounded.
//
// Decoding costs about 0.7 ms per item on the home server's browser, so a newly shown month (60 tiles)
// would add some 45 ms to the frame that lays it out. Tiles are therefore drawn first and their
// placeholders decoded right after, in slices of a few milliseconds, tiles on screen first; a tile
// that leaves before its turn is skipped.
const LIMIT = 4000
const SLICE_MS = 6
const cache = new Map<string, string>()

function decode(hash: string): string | null {
  try {
    const url = thumbHashToDataURL(Uint8Array.from(atob(hash), (c) => c.charCodeAt(0)))
    cache.set(hash, url)
    if (cache.size > LIMIT) cache.delete(cache.keys().next().value!)
    return url
  } catch {
    return null // not a ThumbHash: the plain placeholder shows
  }
}

/** The decoded placeholder if it is already known (no work on the caller's frame). */
export function cachedPlaceholder(hash: string | null | undefined): string | null {
  return (hash && cache.get(hash)) || null
}

interface Request {
  hash: string
  done: (url: string | null) => void
  live: boolean
}
const urgent: Request[] = []
const later: Request[] = []
let scheduled = false

function run() {
  scheduled = false
  const until = performance.now() + SLICE_MS
  while (performance.now() < until) {
    const r = urgent.shift() ?? later.shift()
    if (!r) return
    if (r.live) r.done(cache.get(r.hash) ?? decode(r.hash))
  }
  if (urgent.length || later.length) schedule()
}
function schedule() {
  if (scheduled) return
  scheduled = true
  setTimeout(run) // a task after the render that asked: the tiles are laid out first (not a frame callback,
  // which WebKit delays while it is busy compositing)
}

/** Decodes a placeholder soon; returns a function that cancels the request. */
export function requestPlaceholder(hash: string, urgentFirst: boolean, done: (url: string | null) => void): () => void {
  const r: Request = { hash, done, live: true }
  ;(urgentFirst ? urgent : later).push(r)
  schedule()
  return () => (r.live = false)
}
