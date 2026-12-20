import { intlLocale } from '~~/i18n/plurals'
import type { LensDupItem } from '~/utils/types'

// The rows compared under each copy in duplicate review: label, icon and a display value per item.
// `always` rows are shown even when every copy agrees; the others appear when the copies differ (or
// with "show all details"). Values that are unknown read "—" and never stand in for real data.
export interface DupField {
  key: string
  icon: string
  label: string
  always?: boolean
  important?: boolean
  value: (a: LensDupItem) => string
  // What counts for "different" (defaults to the display value).
  compare?: (a: LensDupItem) => string
}

export function useDupFields() {
  const { t, locale } = useI18n()
  const f = useFormat()
  const placeName = usePlaceName()

  const dateTime = (v: string | number | null | undefined) => {
    if (v === null || v === undefined || v === '') return '—'
    // EXIF dates come as "YYYY:MM:DD HH:MM:SS[±HH:MM]".
    const s = String(v).replace(/^(\d{4}):(\d{2}):(\d{2})/, '$1-$2-$3').replace(' ', 'T')
    const d = new Date(s)
    return Number.isNaN(d.getTime()) ? String(v) : new Intl.DateTimeFormat(intlLocale(locale.value), { dateStyle: 'medium', timeStyle: 'medium' }).format(d)
  }
  const num = (v: unknown) => (typeof v === 'number' ? v : typeof v === 'string' && v.trim() !== '' && !Number.isNaN(Number(v)) ? Number(v) : null)
  const exposure = (v: unknown) => {
    const s = num(v)
    if (s === null || s <= 0) return null
    return s >= 1 ? `${Math.round(s * 10) / 10} s` : `1/${Math.round(1 / s)} s`
  }
  const duration = (s: number) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}`
  const yesNo = (v: boolean) => (v ? t('common.yes') : t('common.no'))
  const list = (items: string[]) => (items.length ? new Intl.ListFormat(intlLocale(locale.value), { style: 'short' }).format(items) : '—')

  const fields: DupField[] = [
    {
      key: 'match',
      icon: 'i-lucide-scan-search',
      label: t('lens.dupes.field.match'),
      always: true,
      value: (a) => {
        const m = a.similarity.match
        if (m === 'self') return t('lens.dupes.match.reference')
        const label = m ? t(`lens.dupes.match.${m}`) : '—'
        return a.similarity.distance !== null ? `${label} · ${t('lens.dupes.similarityValue', { value: Math.max(0, Math.round((1 - a.similarity.distance) * 1000) / 10) })}` : label
      },
      compare: () => '',
    },
    { key: 'filename', icon: 'i-lucide-file-image', label: t('lens.dupes.field.filename'), always: true, value: (a) => a.filename },
    { key: 'format', icon: 'i-lucide-file-search-2', label: t('lens.dupes.field.format'), important: true, value: (a) => `${a.format.toUpperCase()} · ${a.content_type}` },
    { key: 'size', icon: 'i-lucide-weight', label: t('lens.dupes.field.size'), always: true, value: (a) => f.bytes(a.size), compare: (a) => String(a.size) },
    {
      key: 'dimensions',
      icon: 'i-lucide-ratio',
      label: t('lens.dupes.field.dimensions'),
      always: true,
      value: (a) => (a.width && a.height ? `${a.width} × ${a.height} · ${((a.width * a.height) / 1e6).toFixed(1)} MP` : '—'),
    },
    {
      key: 'taken',
      icon: 'i-lucide-calendar',
      label: t('lens.dupes.field.taken'),
      always: true,
      value: (a) => `${f.date(a.taken_at)} · ${t(`lens.dupes.takenSource.${a.taken_source}`)}`,
    },
    { key: 'offset', icon: 'i-lucide-globe', label: t('lens.dupes.field.offset'), value: (a) => (a.exif.offset || a.taken_offset ? `UTC${a.exif.offset || a.taken_offset}` : '—') },
    { key: 'created', icon: 'i-lucide-file-clock', label: t('lens.dupes.field.created'), value: (a) => dateTime(a.exif.create_date) },
    { key: 'modified', icon: 'i-lucide-file-pen', label: t('lens.dupes.field.modified'), important: true, value: (a) => dateTime(a.exif.modify_date) },
    { key: 'uploaded', icon: 'i-lucide-cloud-upload', label: t('lens.dupes.field.uploaded'), value: (a) => f.date(a.uploaded_at) },
    {
      key: 'origin',
      icon: 'i-lucide-stamp',
      label: t('lens.dupes.field.origin'),
      important: true,
      value: (a) => (a.exif_ready ? t(`lens.dupes.origin.${a.origin}`, { software: a.software || '' }) : t('lens.dupes.reading')),
    },
    {
      key: 'camera',
      icon: 'i-lucide-camera',
      label: t('lens.dupes.field.camera'),
      important: true,
      value: (a) => [a.camera.make, a.camera.model].filter(Boolean).join(' ') || '—',
    },
    { key: 'lens', icon: 'i-lucide-aperture', label: t('lens.dupes.field.lens'), value: (a) => a.camera.lens || '—' },
    {
      key: 'exposure',
      icon: 'i-lucide-sun',
      label: t('lens.dupes.field.exposure'),
      value: (a) => {
        const e = a.exif
        const parts = [
          num(e.f_number) ? `f/${num(e.f_number)!.toFixed(1)}` : null,
          exposure(e.exposure),
          num(e.iso) ? `ISO ${num(e.iso)}` : null,
          num(e.focal_length) ? `${Math.round(num(e.focal_length)! * 10) / 10} mm` : null,
        ].filter(Boolean)
        return parts.join(' · ') || '—'
      },
    },
    { key: 'quality', icon: 'i-lucide-award', label: t('lens.dupes.field.quality'), important: true, value: (a) => (num(a.exif.jpeg_quality) ? String(num(a.exif.jpeg_quality)) : '—') },
    {
      key: 'color',
      icon: 'i-lucide-palette',
      label: t('lens.dupes.field.color'),
      value: (a) => [a.exif.color_profile, num(a.exif.bit_depth) ? `${num(a.exif.bit_depth)}-bit` : null].filter(Boolean).join(' · ') || '—',
    },
    {
      key: 'location',
      icon: 'i-lucide-map-pin',
      label: t('lens.dupes.field.location'),
      important: true,
      value: (a) => {
        const l = a.location
        if (!l) return t('lens.dupes.none')
        const coords = `${l.latitude.toFixed(4)}, ${l.longitude.toFixed(4)}`
        return l.place ? `${placeName(l.place)} · ${coords}` : coords
      },
      compare: (a) => (a.location ? `${a.location.latitude.toFixed(3)},${a.location.longitude.toFixed(3)}` : ''),
    },
    { key: 'albums', icon: 'i-lucide-book-image', label: t('lens.dupes.field.albums'), always: true, value: (a) => list(a.albums.map((x) => x.title)) },
    { key: 'people', icon: 'i-lucide-users-round', label: t('lens.dupes.field.people'), important: true, value: (a) => list(a.people.map((x) => x.name)) },
    { key: 'favorite', icon: 'i-lucide-heart', label: t('lens.dupes.field.favorite'), important: true, value: (a) => yesNo(a.favorite) },
    { key: 'archived', icon: 'i-lucide-archive', label: t('lens.dupes.field.archived'), value: (a) => yesNo(a.archived) },
    {
      key: 'live',
      icon: 'i-lucide-circle-play',
      label: t('lens.dupes.field.live'),
      important: true,
      value: (a) => (a.live ? t('lens.dupes.liveWith', { size: f.bytes(a.motion_size) }) : t('common.no')),
    },
    { key: 'duration', icon: 'i-lucide-timer', label: t('lens.dupes.field.duration'), value: (a) => (a.kind === 'video' && a.duration ? duration(a.duration) : '—') },
    {
      key: 'video',
      icon: 'i-lucide-clapperboard',
      label: t('lens.dupes.field.video'),
      value: (a) => {
        const e = a.exif
        if (a.kind !== 'video') return '—'
        return [
          e.video_codec ? String(e.video_codec).toUpperCase() + (e.video_profile ? ` ${e.video_profile}` : '') : null,
          num(e.frame_rate) ? `${num(e.frame_rate)} fps` : null,
          num(e.bit_rate) ? `${(num(e.bit_rate)! / 1e6).toFixed(1)} Mbit/s` : null,
          e.audio_codec ? `${t('lens.dupes.audio')} ${String(e.audio_codec).toUpperCase()}` : null,
        ]
          .filter(Boolean)
          .join(' · ') || '—'
      },
    },
    {
      key: 'source',
      icon: 'i-lucide-import',
      label: t('lens.dupes.field.source'),
      value: (a) => (a.source ? t('lens.dupes.importedFrom', { source: a.source.charAt(0).toUpperCase() + a.source.slice(1) }) : t('lens.dupes.uploadedHere')),
    },
    { key: 'links', icon: 'i-lucide-link', label: t('lens.dupes.field.links'), important: true, value: (a) => (a.links ? String(a.links) : t('lens.dupes.none')) },
    { key: 'sha256', icon: 'i-lucide-fingerprint', label: t('lens.dupes.field.sha256'), value: (a) => (a.sha256 ? `${a.sha256.slice(0, 12)}…${a.sha256.slice(-6)}` : '—'), compare: (a) => a.sha256 || '' },
    { key: 'frees', icon: 'i-lucide-hard-drive', label: t('lens.dupes.field.frees'), value: (a) => (a.frees ? f.bytes(a.frees) : t('lens.dupes.freesNothing')) },
  ]

  // Which fields differ between the copies of a group.
  function differing(items: LensDupItem[]) {
    const out = new Set<string>()
    for (const field of fields) {
      const key = field.compare ?? field.value
      if (new Set(items.map((a) => key(a))).size > 1) out.add(field.key)
    }
    return out
  }

  // Embedded tags not already shown in a row (the "all embedded metadata" list).
  const shown = new Set(['make', 'model', 'lens', 'f_number', 'exposure', 'iso', 'focal_length', 'create_date', 'modify_date', 'offset', 'jpeg_quality', 'color_profile', 'bit_depth', 'video_codec', 'video_profile', 'frame_rate', 'bit_rate', 'audio_codec'])
  const extraTags = (a: LensDupItem) => Object.entries(a.exif).filter(([k]) => !shown.has(k)).sort(([x], [y]) => x.localeCompare(y))

  return { fields, differing, extraTags, dateTime }
}
