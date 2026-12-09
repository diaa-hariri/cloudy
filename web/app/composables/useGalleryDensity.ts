// Gallery density: the target row height of justified galleries, five steps, remembered per browser.
// Immich uses 235 px on desktops and 100 px on phones; Cloudy's middle step matches that. The step is
// shared state (every gallery and size control sees the same value) and saved in a cookie.
const DESKTOP = [140, 185, 235, 300, 380]
const PHONE = [72, 86, 100, 128, 160]

export function useGalleryDensity() {
  const cookie = useCookie<number>('cloudy_lens_density', { default: () => 2, sameSite: 'strict', maxAge: 60 * 60 * 24 * 365 })
  const saved = Number(cookie.value)
  const step = useState<number>('lens-density', () => (Number.isFinite(saved) ? Math.min(4, Math.max(0, Math.round(saved))) : 2))
  const level = computed({
    get: () => step.value,
    set: (v: number) => {
      step.value = Math.min(4, Math.max(0, Math.round(v)))
      cookie.value = step.value
    },
  })
  const rowHeight = (width: number) => (width < 640 ? PHONE : DESKTOP)[level.value]!
  return { level, rowHeight, steps: DESKTOP.length }
}
