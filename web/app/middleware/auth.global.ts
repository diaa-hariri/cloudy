import { safeNext } from '~/utils/navigation'

// Pages are private unless they declare `meta: { guest: true }` (sign-in, recovery, link pages).
// The API enforces every permission itself; this only decides which screen to show.
export default defineNuxtRouteMiddleware(async (to) => {
  const { session, load } = useSession()
  if (session.value === undefined) {
    try {
      await load()
    } catch {
      session.value = null
    }
  }
  const guest = to.meta.guest === true
  if (!session.value && !guest) {
    return navigateTo({ path: '/signin', query: to.fullPath !== '/' ? { next: to.fullPath } : {} })
  }
  if (session.value && to.meta.guestOnly) return navigateTo(safeNext(to.query.next) || '/')
})

