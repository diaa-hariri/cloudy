// OpenID `ui_locales` (space-separated language tags, most preferred first): a native app opens the sign-in
// page in the app's language rather than the browser's. Runs before auth.global so the sign-in page it
// redirects to is already in that language; the choice is remembered like any other (cloudy_lang cookie).
export default defineNuxtRouteMiddleware(async (to) => {
  const wanted = to.query.ui_locales
  if (typeof wanted !== 'string' || !wanted) return
  const i18n = useNuxtApp().$i18n
  const supported = i18n.locales.value.map((l) => (typeof l === 'string' ? l : l.code))
  const code = wanted
    .split(/\s+/)
    .map((tag) => tag.slice(0, 2).toLowerCase())
    .find((c) => supported.includes(c as never))
  if (code && code !== i18n.locale.value) await i18n.setLocale(code as 'en' | 'fr' | 'ar')
})
