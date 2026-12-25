import type { DropdownMenuItem } from '@nuxt/ui'
import type { LensVideoSource, VideoSourceChoice } from '~/utils/types'

// Where a video comes from (D-217): the words for it, and the person's own answer, which always wins.
export const VIDEO_SOURCES: { key: VideoSourceChoice; icon: string }[] = [
  { key: 'instagram', icon: 'i-lucide-clapperboard' },
  { key: 'whatsapp', icon: 'i-lucide-message-circle' },
  { key: 'tiktok', icon: 'i-lucide-music-2' },
  { key: 'facebook', icon: 'i-lucide-users' },
  { key: 'youtube', icon: 'i-lucide-tv' },
  { key: 'snapchat', icon: 'i-lucide-ghost' },
  { key: 'social', icon: 'i-lucide-share-2' },
  { key: 'camera', icon: 'i-lucide-video' },
  { key: 'download', icon: 'i-lucide-download' },
  { key: 'unknown', icon: 'i-lucide-circle-help' },
]

export function useVideoSource() {
  const { t } = useI18n()
  const api = useApi()
  const toast = useToast()
  const errorText = useErrorText()
  const lens = useLens()
  const label = (s: LensVideoSource) => (s.origin ? t(`lens.source.names.${s.origin}`) : s.via ? t(`lens.source.names.${s.via}`) : t('lens.source.names.unknown'))
  // The one shown as chosen: the origin, or WhatsApp when only the arrival is known.
  const chosen = (s?: LensVideoSource | null): VideoSourceChoice | null => (!s ? null : (s.origin ?? (s.via === 'whatsapp' ? 'whatsapp' : s.by === 'person' ? 'unknown' : null)))
  async function answer(ids: string[], source: VideoSourceChoice | null) {
    try {
      let sources: Record<string, LensVideoSource> = {}
      for (let i = 0; i < ids.length; i += 200) sources = { ...sources, ...(await api.post<{ sources: Record<string, LensVideoSource> }>('/lens/video-sources', { ids: ids.slice(i, i + 200), source })).sources }
      toast.add({ title: source ? t('lens.source.saved', { source: t(`lens.source.names.${source}`), count: ids.length }, ids.length) : t('lens.source.automatic'), color: 'success', icon: 'i-lucide-circle-check' })
      lens.changed()
      return sources
    } catch (e) {
      toast.add({ title: errorText(e), color: 'error' })
      return null
    }
  }
  const items = (now: LensVideoSource | null | undefined, choose: (source: VideoSourceChoice | null) => void): DropdownMenuItem[][] => [
    VIDEO_SOURCES.map((s) => ({ label: t(`lens.source.names.${s.key}`), icon: s.icon, type: 'checkbox' as const, checked: chosen(now) === s.key, onSelect: () => choose(s.key) })),
    ...(now?.by === 'person' ? [[{ label: t('lens.source.letCloudy'), icon: 'i-lucide-wand-sparkles', onSelect: () => choose(null) }]] : []),
  ]
  return { label, answer, items }
}
