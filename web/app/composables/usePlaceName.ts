// "Place, Region, Country" with the country named in the interface language (codes come from the server).
export function usePlaceName() {
  const { locale } = useI18n()
  const regions = computed(() => {
    try {
      return new Intl.DisplayNames([locale.value], { type: 'region' })
    } catch {
      return null
    }
  })
  return (p: { name: string; region: string | null; country: string } | null | undefined, withRegion = true) => {
    if (!p) return ''
    const country = (p.country && regions.value?.of(p.country.toUpperCase())) || p.country
    return [p.name, withRegion && p.region !== p.name ? p.region : null, country].filter(Boolean).join(', ')
  }
}
