import type { AppId, AppsMap } from '~/utils/types'

// The apps an administrator can grant in Users and Invitations (D-190): every installed app, in the order these
// pages always used (Drive, Lens), then Basket, Agenda, Tempo, Flow. The administrator's session lists each installed app
// in `app_states`, on or off; an app turned off for the server can still be granted (it applies once it is on).
const ORDER: AppId[] = ['drive', 'lens', 'basket', 'agenda', 'tempo', 'flow']

export function useAdminApps() {
  const { session } = useSession()
  const ids = computed<AppId[]>(() => {
    const states = session.value?.app_states
    return ORDER.filter((a) => a === 'drive' || a === 'lens' || (!!states && a in states))
  })
  const isOff = (a: AppId) => session.value?.app_states?.[a] === false
  /** One value per installed app: `from` where it has one, otherwise `fallback(app)`. */
  const map = (from: AppsMap, fallback: (a: AppId) => boolean): Record<AppId, boolean> =>
    Object.fromEntries(ids.value.map((a) => [a, from[a] ?? fallback(a)])) as Record<AppId, boolean>
  return { ids, isOff, map }
}
