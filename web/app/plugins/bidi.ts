// Arabic: user content placed in a translated sentence (a file, album or person name) is isolated with
// FSI…PDI, so a Latin name and its punctuation keep their order in right-to-left text (as `L10n.isolate` on
// the iPhone). Only string parameters change; counts and keys stay as they are.
const FSI = '\u2068'
const PDI = '\u2069'
const MIXED = /[^\s\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]/

type Translate = (...args: unknown[]) => string

export default defineNuxtPlugin((nuxtApp) => {
  const composer = nuxtApp.$i18n as unknown as { t: Translate; locale: { value: string } }
  const original = composer.t
  // Only text that can be reordered: anything beyond Arabic letters and spaces (Latin, digits, punctuation).
  const isolate = (value: unknown) =>
    typeof value === 'string' && MIXED.test(value) && !value.startsWith(FSI) ? FSI + value + PDI : value
  const t: Translate = (...args) => {
    const named = args[1]
    if (composer.locale.value !== 'ar' || !named || typeof named !== 'object' || Array.isArray(named)) {
      return original(...args)
    }
    const values = Object.fromEntries(Object.entries(named).map(([k, v]) => [k, isolate(v)]))
    return original(args[0], values, ...args.slice(2))
  }
  composer.t = t
  nuxtApp.vueApp.config.globalProperties.$t = t
})
