// Cloudy web (Milestone 4 foundation). A client-rendered app generated to static files and served by
// Cloudy's edge next to the API, so no Node process runs in production. Everything it loads comes
// from the same origin: fonts and icons are bundled, nothing is fetched from third parties.
import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

// Icons named in TypeScript (utils, composables) are invisible to the icon scan, which reads components:
// collect them here so every icon the app can show is in the bundle.
const scriptIcons = ['app/utils', 'app/composables'].flatMap((dir) => {
  const path = fileURLToPath(new URL(`./${dir}/`, import.meta.url))
  return readdirSync(path)
    .filter((f: string) => f.endsWith('.ts'))
    .flatMap((f: string) => [...readFileSync(path + f, 'utf8').matchAll(/i-lucide-([a-z0-9-]+)/g)].map((m) => `lucide:${m[1]}`))
})

export default defineNuxtConfig({
  compatibilityDate: '2026-12-01',
  ssr: false,
  devtools: { enabled: false },
  telemetry: false,
  modules: ['@nuxt/ui', '@nuxtjs/i18n'],
  css: ['~/assets/css/main.css'],
  app: {
    head: {
      title: 'Cloudy',
      htmlAttrs: { lang: 'en', dir: 'ltr' },
      meta: [
        { name: 'viewport', content: 'width=device-width, initial-scale=1, viewport-fit=cover' },
        { name: 'color-scheme', content: 'light dark' },
        { name: 'robots', content: 'noindex, nofollow' },
      ],
      // The design's favicon set (01-identite/web/favicon), linked as its README specifies.
      link: [
        { rel: 'icon', href: '/favicon.ico', sizes: '48x48' },
        { rel: 'icon', type: 'image/svg+xml', href: '/favicon.svg' },
        { rel: 'apple-touch-icon', href: '/apple-touch-icon.png' },
        { rel: 'manifest', href: '/site.webmanifest' },
      ],
      // Before the first paint (public/boot.js): the start-up logo of the space being opened and the
      // "Reduce motion" choice. A small blocking file, since the CSP forbids inline scripts.
      script: [{ src: '/boot.js', tagPosition: 'head' }],
    },
    // The start-up logo stays until Cloudy is ready (plugins/splash.client.ts), not until the first page
    // resolves: without an id, Nuxt leaves its removal to that plugin.
    spaLoaderAttrs: { id: '', 'data-cloudy-boot': '' },
  },
  // Self-hosted fonts come from @fontsource (see main.css); @nuxt/fonts would download at build time.
  ui: { fonts: false },
  colorMode: { storageKey: 'cloudy-color-mode', classSuffix: '' },
  icon: {
    // Icons are compiled into the bundle; the app never asks an icon API.
    provider: 'none',
    // Drawn for Cloudy: Flow's sprint track (design "Flow").
    customCollections: [{ prefix: 'cloudy', dir: './app/assets/icons' }],
    clientBundle: {
      includeCustomCollections: true,
      scan: true,
      // Defaults used inside Nuxt UI components (not visible to the source scan).
      icons: [
        'lucide:arrow-left', 'lucide:arrow-right', 'lucide:check', 'lucide:chevron-down', 'lucide:chevron-left',
        'lucide:chevron-right', 'lucide:chevron-up', 'lucide:chevrons-left', 'lucide:chevrons-right', 'lucide:x',
        'lucide:copy', 'lucide:copy-check', 'lucide:moon', 'lucide:sun', 'lucide:monitor', 'lucide:ellipsis',
        'lucide:arrow-up-right', 'lucide:loader-circle', 'lucide:minus', 'lucide:plus', 'lucide:search',
        'lucide:eye', 'lucide:eye-off', 'lucide:info', 'lucide:circle-check', 'lucide:triangle-alert',
        'lucide:circle-x', 'lucide:grip-vertical', 'lucide:panel-left-close', 'lucide:panel-left-open',
        ...new Set(scriptIcons),
      ],
    },
  },
  i18n: {
    strategy: 'no_prefix',
    defaultLocale: 'en',
    locales: [
      { code: 'en', language: 'en', name: 'English', file: 'en.json', dir: 'ltr' },
      { code: 'fr', language: 'fr', name: 'Français', file: 'fr.json', dir: 'ltr' },
      { code: 'ar', language: 'ar', name: 'العربية', file: 'ar.json', dir: 'rtl' },
    ],
    // Guests: browser language, remembered in a cookie. Signed-in users: their account preference.
    detectBrowserLanguage: { useCookie: true, cookieKey: 'cloudy_lang', cookieSecure: false, fallbackLocale: 'en' },
    // CLDR plural forms for Arabic (six) and French (0 is singular): i18n/plurals.ts.
    vueI18n: './i18n.config.ts',
  },
  // The entry import map must be inline (browsers ignore `src` on import maps), which the CSP forbids.
  experimental: { entryImportMap: false },
  // Fonts and other assets always become files: the CSP has no `data:` source for fonts.
  vite: { build: { sourcemap: false, assetsInlineLimit: 0 } },
  typescript: { strict: true },
})
