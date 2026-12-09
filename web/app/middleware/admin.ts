// Administration screens are only offered to administrators; the API enforces the same rule.
export default defineNuxtRouteMiddleware(() => {
  const { session } = useSession()
  if (!session.value?.admin) return navigateTo('/')
})
