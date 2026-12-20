// Map styles for Lens (MapLibre GL JS). Everything comes from this server:
// - with /maps/world.pmtiles (OpenStreetMap vector tiles, `cloudy.sh maps-install`): the Protomaps basemap,
//   light or dark, labels in the interface language where OpenStreetMap has them;
// - without it: a local fallback from bundled Natural Earth borders (1:50m) and GeoNames cities.
// Fonts and sprites: /maps (`cloudy.sh maps-assets`). Nothing is requested from third parties.
import type { StyleSpecification } from 'maplibre-gl'
import { ALPHA2 } from '~/utils/countryCodes'

type Feature = { type: 'Feature'; properties: Record<string, unknown>; geometry: { type: string; coordinates: unknown } }
export type FeatureCollection = { type: 'FeatureCollection'; features: Feature[] }

export type MapMode = 'tiles' | 'basic'

let modeProbe: Promise<MapMode> | null = null
let protocolReady = false
let workerReady = false

export async function setupMapLibre() {
  const maplibre = await import('maplibre-gl')
  if (!workerReady) {
    // The worker is served from this origin like any build asset (the CSP allows no blob: workers).
    const worker = (await import('maplibre-gl/dist/maplibre-gl-worker.mjs?url')).default
    maplibre.setWorkerUrl(worker)
    workerReady = true
  }
  if (!protocolReady) {
    const { Protocol } = await import('pmtiles')
    maplibre.addProtocol('pmtiles', new Protocol({ metadata: true }).tile)
    protocolReady = true
  }
  return maplibre
}

export function mapMode(): Promise<MapMode> {
  modeProbe ??= fetch('/maps/world.pmtiles', { method: 'HEAD' })
    .then((r) => (r.ok ? 'tiles' : 'basic'))
    .catch(() => 'basic' as MapMode)
  return modeProbe
}

const FONTS = { regular: ['Noto Sans Regular'], medium: ['Noto Sans Medium'] }
// [minimum population, below this population, from zoom]
const CITY_TIERS: [number, number, number][] = [
  [5_000_000, 1e12, 2.5],
  [1_500_000, 5_000_000, 4],
  [400_000, 1_500_000, 5],
  [100_000, 400_000, 6.5],
]

export async function mapStyle(opts: { dark: boolean; lang: string; mode: MapMode }): Promise<StyleSpecification> {
  const origin = window.location.origin
  const glyphs = `${origin}/maps/fonts/{fontstack}/{range}.pbf`
  if (opts.mode === 'tiles') {
    const { layers, namedFlavor } = await import('@protomaps/basemaps')
    return {
      version: 8,
      glyphs,
      sprite: `${origin}/maps/sprites/v4/${opts.dark ? 'dark' : 'light'}`,
      sources: {
        protomaps: {
          type: 'vector',
          url: `pmtiles://${origin}/maps/world.pmtiles`,
          attribution: '© <a href="https://openstreetmap.org/copyright" rel="noreferrer" target="_blank">OpenStreetMap</a> · Protomaps',
        },
      },
      layers: layers('protomaps', namedFlavor(opts.dark ? 'dark' : 'light'), { lang: opts.lang }),
    }
  }
  const [countries, cities] = await Promise.all([countryData(opts.lang), cityData(opts.lang)])
  const c = opts.dark
    ? { water: '#0d1722', land: '#1b2531', border: '#46566a', text: '#d6dde6', halo: '#0d1722', city: '#9fb0c3' }
    : { water: '#d7e6f2', land: '#f6f4f0', border: '#b6aea4', text: '#3f4852', halo: '#f6f4f0', city: '#5d6874' }
  return {
    version: 8,
    glyphs,
    sources: {
      countries: { type: 'geojson', data: countries.shapes as never, attribution: 'Natural Earth · GeoNames' },
      labels: { type: 'geojson', data: countries.labels as never },
      cities: { type: 'geojson', data: cities as never },
    },
    layers: [
      { id: 'water', type: 'background', paint: { 'background-color': c.water } },
      { id: 'land', type: 'fill', source: 'countries', paint: { 'fill-color': c.land } },
      { id: 'borders', type: 'line', source: 'countries', paint: { 'line-color': c.border, 'line-width': ['interpolate', ['linear'], ['zoom'], 1, 0.4, 6, 1.2] } },
      // Larger cities appear first; zoom is not allowed in filters, so each size is its own layer.
      ...CITY_TIERS.flatMap(([min, max, zoom]) => [
        {
          id: `city-dots-${zoom}`,
          type: 'circle' as const,
          source: 'cities',
          minzoom: zoom,
          filter: ['all', ['>=', ['get', 'p'], min], ['<', ['get', 'p'], max]] as never,
          paint: { 'circle-radius': 2.5, 'circle-color': c.city, 'circle-stroke-color': c.halo, 'circle-stroke-width': 1 },
        },
        {
          id: `city-labels-${zoom}`,
          type: 'symbol' as const,
          source: 'cities',
          minzoom: zoom,
          filter: ['all', ['>=', ['get', 'p'], min], ['<', ['get', 'p'], max]] as never,
          layout: {
            'text-field': ['get', 'n'] as never,
            'text-font': FONTS.regular,
            'text-size': ['interpolate', ['linear'], ['zoom'], 3, 11, 8, 14] as never,
            'text-offset': [0, 0.8] as [number, number],
            'text-anchor': 'top' as const,
            'symbol-sort-key': ['-', 0, ['get', 'p']] as never,
          },
          paint: { 'text-color': c.text, 'text-halo-color': c.halo, 'text-halo-width': 1.4 },
        },
      ]),
      {
        id: 'country-labels',
        type: 'symbol',
        source: 'labels',
        maxzoom: 8,
        layout: {
          'text-field': ['get', 'name'],
          'text-font': FONTS.medium,
          'text-size': ['interpolate', ['linear'], ['zoom'], 1, 10, 5, 15],
          'text-transform': 'uppercase',
          'text-letter-spacing': 0.08,
          'text-max-width': 7,
          'symbol-sort-key': ['-', 0, ['get', 'area']],
        },
        paint: { 'text-color': c.text, 'text-halo-color': c.halo, 'text-halo-width': 1.6, 'text-opacity': 0.85 },
      },
    ],
  }
}

// --- fallback data ---------------------------------------------------------------------------------------

type Topology = {
  transform: { scale: [number, number]; translate: [number, number] }
  arcs: [number, number][][]
  objects: { countries: { geometries: { type: string; id?: string; properties?: { name?: string }; arcs: number[][] | number[][][] }[] } }
}

const shapeCache = new Map<string, Promise<{ shapes: FeatureCollection; labels: FeatureCollection }>>()

function countryData(lang: string) {
  if (!shapeCache.has(lang)) shapeCache.set(lang, buildCountries(lang))
  return shapeCache.get(lang)!
}

async function buildCountries(lang: string) {
  const topo = (await import('world-atlas/countries-50m.json')).default as unknown as Topology
  const [sx, sy] = topo.transform.scale
  const [tx, ty] = topo.transform.translate
  const arcs = topo.arcs.map((arc) => {
    let x = 0
    let y = 0
    return arc.map(([dx, dy]) => {
      x += dx
      y += dy
      return [x * sx + tx, y * sy + ty] as [number, number]
    })
  })
  const ring = (indexes: number[]) => {
    const out: [number, number][] = []
    for (const i of indexes) {
      const arc = i < 0 ? [...arcs[~i]!].reverse() : arcs[i]!
      out.push(...(out.length ? arc.slice(1) : arc))
    }
    return out
  }
  // Country names in the interface language (Natural Earth ids are ISO 3166 numeric codes).
  let names: Intl.DisplayNames | null = null
  try {
    names = new Intl.DisplayNames([lang], { type: 'region' })
  } catch {
    names = null
  }
  const shapes: Feature[] = []
  const labels: Feature[] = []
  for (const g of topo.objects.countries.geometries) {
    const polygons = g.type === 'Polygon' ? [g.arcs as number[][]] : g.type === 'MultiPolygon' ? (g.arcs as number[][][]) : []
    if (!polygons.length) continue
    const coordinates = polygons.map((p) => p.map(ring))
    let name = g.properties?.name ?? ''
    const code = g.id ? ALPHA2[g.id] : undefined
    try {
      if (code && names) name = names.of(code) ?? name
    } catch {
      // unknown code: keep the English name
    }
    shapes.push({ type: 'Feature', properties: { name }, geometry: { type: 'MultiPolygon', coordinates } })
    // Label at the centroid of the largest polygon's outer ring.
    let best: { area: number; x: number; y: number } | null = null
    for (const poly of coordinates) {
      const outer = poly[0]!
      let a = 0
      let cx = 0
      let cy = 0
      for (let i = 0, j = outer.length - 1; i < outer.length; j = i++) {
        const f = outer[j]![0] * outer[i]![1] - outer[i]![0] * outer[j]![1]
        a += f
        cx += (outer[j]![0] + outer[i]![0]) * f
        cy += (outer[j]![1] + outer[i]![1]) * f
      }
      if (!a) continue
      const area = Math.abs(a / 2)
      if (!best || area > best.area) best = { area, x: cx / (3 * a), y: cy / (3 * a) }
    }
    if (best && name) labels.push({ type: 'Feature', properties: { name, area: best.area }, geometry: { type: 'Point', coordinates: [best.x, best.y] } })
  }
  return {
    shapes: { type: 'FeatureCollection', features: shapes } as FeatureCollection,
    labels: { type: 'FeatureCollection', features: labels } as FeatureCollection,
  }
}

// City labels named in the map's language (one request per language).
const cityCache = new Map<string, Promise<FeatureCollection>>()
function cityData(lang: string) {
  const cached = cityCache.get(lang)
  if (cached) return cached
  const loading = fetch('/api/cloudy/v1/lens/places/cities', { credentials: 'same-origin', headers: { Accept: 'application/json', 'Accept-Language': lang } })
    .then((r) => (r.ok ? r.json() : { cities: [] }))
    .then(({ cities }: { cities: [string, string, number, number, number][] }) => ({
      type: 'FeatureCollection' as const,
      features: cities.map(([n, cc, lat, lon, p]) => ({ type: 'Feature' as const, properties: { n, cc, p }, geometry: { type: 'Point', coordinates: [lon, lat] } })),
    }))
    .catch(() => ({ type: 'FeatureCollection' as const, features: [] }))
  cityCache.set(lang, loading)
  return loading
}
