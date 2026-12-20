import type { LocationQuery } from 'vue-router'
import type { LensSearchFilters, LensSearchOptions } from '~/utils/types'

// The search filters in the address (shared by the search panel, the results page, Explore, places and
// people), with the older parameter names other pages still use (person, place, archived, mode=smart).
export const SEARCH_KEYS = [
  'q', 'mode', 'sort', 'people', 'people_match', 'country', 'region', 'city', 'location', 'bbox', 'from', 'to',
  'added_from', 'added_to', 'kind', 'make', 'model', 'lens', 'favorite', 'archive', 'album', 'no_album',
] as const
export type SearchKey = (typeof SEARCH_KEYS)[number]

export function readSearchQuery(query: LocationQuery): LensSearchFilters {
  const f: Record<string, string> = {}
  for (const k of SEARCH_KEYS) {
    const v = query[k]
    if (typeof v === 'string' && v) f[k] = v
  }
  const legacy = (k: string) => (typeof query[k] === 'string' && query[k] ? (query[k] as string) : undefined)
  if (!f.people && legacy('person')) f.people = legacy('person')!
  if (!f.city && legacy('place')) f.city = legacy('place')!
  if (!f.archive && legacy('archived')) f.archive = 'include'
  if (f.mode === ('smart' as string)) f.mode = 'context'
  return f as LensSearchFilters
}

/** Filters other than the text, the mode and the order. */
export function activeFilterCount(f: LensSearchFilters) {
  return Object.keys(f).filter((k) => !['q', 'mode', 'sort', 'people_match'].includes(k)).length
}

// Filter options of the caller's library, shared and kept for a minute (the server caches them too).
export function useSearchOptions() {
  const lens = useLens()
  const { locale } = useI18n()
  // Kept a minute, and per language: place labels come in the interface language.
  const state = useState<{ at: number; lang: string; data: LensSearchOptions | null }>('lens-search-options', () => ({ at: 0, lang: '', data: null }))
  let pending: Promise<LensSearchOptions | null> | null = null
  async function load(force = false) {
    if (!force && state.value.data && state.value.lang === locale.value && Date.now() - state.value.at < 60_000) return state.value.data
    pending ??= lens
      .searchOptions()
      .then((data) => {
        state.value = { at: Date.now(), lang: locale.value, data }
        return data
      })
      .catch(() => state.value.data)
      .finally(() => (pending = null))
    return pending
  }
  return { options: computed(() => state.value.data), load }
}

// Localised names of countries (codes from the server), with "Unknown" for '-'.
export function useCountryName() {
  const { locale, t } = useI18n()
  const names = computed(() => {
    try {
      return new Intl.DisplayNames([locale.value], { type: 'region' })
    } catch {
      return null
    }
  })
  return (code: string | null | undefined) => {
    if (!code || code === '-') return t('lens.search.unknownPlace')
    return names.value?.of(code.toUpperCase()) || code
  }
}
