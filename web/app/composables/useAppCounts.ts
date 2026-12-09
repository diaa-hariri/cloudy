import type { DriveCounts, LensCounts } from '~/utils/types'

// Item counts beside the navigation and on Home (design: sidebar counts, app tiles). Shared per tab and
// reloaded after every change an app reports (its `revision`), so they follow uploads, trash and moves.
export function useAppCounts() {
  const api = useApi()
  const { session } = useSession()
  const lens = useState<LensCounts | null>('counts-lens', () => null)
  const drive = useState<DriveCounts | null>('counts-drive', () => null)
  async function refresh(app?: 'lens' | 'drive') {
    const apps = session.value?.apps
    await Promise.all([
      (!app || app === 'lens') && apps?.lens ? api.get<LensCounts>('/lens/counts').then((c) => (lens.value = c)).catch(() => {}) : null,
      (!app || app === 'drive') && apps?.drive ? api.get<DriveCounts>('/drive/counts').then((c) => (drive.value = c)).catch(() => {}) : null,
    ])
  }
  return { lens, drive, refresh }
}
