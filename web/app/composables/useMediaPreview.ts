// Hover previews of videos and Live Photos (shared by every Lens thumbnail).
//
// - One preview plays at a time across the page: starting one stops the previous.
// - Nothing is requested until the pointer rests on a tile (HOVER_DELAY), so moving across a grid or
//   scrolling costs no network; leaving cancels the timer and, if loading began, aborts the request.
// - The preview is the worker's motion.mp4 (first seconds, ≤720 px, silent, fast start): a few hundred
//   kilobytes instead of the original.
// - Off when the account turned it off, when the system asks for reduced motion, and on data saver.
import type { Account } from '~/utils/types'

const HOVER_DELAY = 220

type Stop = () => void
let active: { id: string; stop: Stop } | null = null
let watchingMotion = false

export function claimPreview(id: string, stop: Stop) {
  if (active && active.id !== id) active.stop()
  active = { id, stop }
}
export function releasePreview(id: string) {
  if (active?.id === id) active = null
}

export function useHoverPreferences() {
  const prefs = useState<{ video: boolean; live: boolean } | null>('lens-hover-prefs', () => null)
  const loading = useState<boolean>('lens-hover-loading', () => false)
  const reduced = useState<boolean>('lens-reduced-motion', () => false)
  const api = useApi()
  if (import.meta.client && !prefs.value && !loading.value) {
    loading.value = true
    api
      .get<Account>('/account')
      .then((a) => (prefs.value = { video: a.preferences.hover_video !== false, live: a.preferences.hover_live !== false }))
      .catch(() => (prefs.value = { video: true, live: true }))
      .finally(() => (loading.value = false))
  }
  if (import.meta.client && !watchingMotion) {
    watchingMotion = true
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)')
    reduced.value = mq.matches
    mq.addEventListener?.('change', (e) => (reduced.value = e.matches))
  }
  const saveData = import.meta.client && (navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData === true
  return {
    prefs,
    set(next: { video: boolean; live: boolean }) {
      prefs.value = next
    },
    allowed(kind: 'video' | 'live') {
      if (reduced.value || saveData || !prefs.value) return false
      return kind === 'video' ? prefs.value.video : prefs.value.live
    },
    reduced,
    HOVER_DELAY,
  }
}
