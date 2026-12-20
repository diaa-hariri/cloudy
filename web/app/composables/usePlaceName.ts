// "Place, Region, Country" with the country named in the interface language (codes come from the server;
// place and region names come in that language too). The region is left out when it repeats the place,
// judged on the stored names: Geneva, canton of Geneva is "Genève, Suisse", not "Genève, Canton de Genève".
export function usePlaceName() {
  const { locale } = useI18n()
  const regions = computed(() => {
    try {
      return new Intl.DisplayNames([locale.value], { type: 'region' })
    } catch {
      return null
    }
  })
  return (p: { name: string; region: string | null; country: string; original_name?: string; original_region?: string } | null | undefined, withRegion = true) => {
    if (!p) return ''
    const country = (p.country && regions.value?.of(p.country.toUpperCase())) || p.country
    return [p.name, withRegion && !sameRegion(p) ? p.region : null, country].filter(Boolean).join(', ')
  }
}

// Whether a place's region only repeats its name (compared on the stored, untranslated names).
export function sameRegion(p: { name: string; region: string | null; original_name?: string; original_region?: string }) {
  return (p.original_region ?? p.region) === (p.original_name ?? p.name)
}
