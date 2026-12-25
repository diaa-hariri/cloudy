// The animated logo (design 06-animations): shown at start-up and when moving to another space (Cloudy,
// Lens, Drive, Basket, Agenda, Tempo, Flow), only while the destination cannot show anything for more than about 300 ms, then the
// interface arrives with "appswitch". It covers a blank screen, never a page that has rendered:
//
// - Start-up: the boot logo is on screen from the first paint; it leaves once the page has resolved and
//   the work it registered with `useSplash().hold` (Home's figures, the first gallery or folder listing)
//   has settled.
// - Space switch: 300 ms after navigation starts, the logo is drawn only if the new page has not rendered
//   yet, or if work it registered with `useSplash().block` (an app gate: nothing to show until the app's
//   status is known) is still running. A page that has rendered cancels the pending decision at once:
//   its own loading states (skeletons) show the data that is still on its way, so data that arrives
//   late can never bring the logo back over it. Once drawn, the logo also waits for `hold` work.
//
// Work that hangs is not waited for beyond HOLD_LIMIT_MS: the page then shows its own loading state.
// Never decided by a fixed timer alone, and the same in every engine.
export type Space = 'cloudy' | 'lens' | 'drive' | 'basket' | 'agenda' | 'tempo' | 'flow'
const SHOW_AFTER_MS = 300
const EXIT_MS = 266 // the design's fade: the last 14 % of 1.9 s
const HOLD_LIMIT_MS = 8000

export const spaceOf = (path: string): Space | null =>
  (/^\/(lens|drive|basket|agenda|tempo|flow)(\/|$)/.exec(path)?.[1] as Space | undefined) ?? (/^\/((account|admin)(\/.*)?)?$/.test(path) ? 'cloudy' : null)

type Shown = { splash: HTMLElement; node: HTMLElement; limit: ReturnType<typeof setTimeout> }

export default defineNuxtPlugin({
  name: 'cloudy-splash',
  setup(nuxtApp) {
    const wrapper = document.querySelector<HTMLElement>('[data-cloudy-boot]')
    const bootSplash = wrapper?.querySelector<HTMLElement>('.cloudy-splash') ?? null
    // The template is the only copy of the logos: a detached copy serves later space switches.
    const template = bootSplash ? (bootSplash.cloneNode(true) as HTMLElement) : null
    const pending = new Set<Promise<unknown>>() // what a shown logo waits for
    const blocking = new Set<Promise<unknown>>() // what the destination of a switch cannot render without
    let shown: Shown | null = null
    let armed: { timer: ReturnType<typeof setTimeout>; target: Space } | null = null
    let pageReady = false

    // Whether the logo has started to draw (its delay is over), read from the animation itself.
    function drawn(splash: HTMLElement) {
      const a = splash.querySelector('.s-tile')?.getAnimations?.()[0]
      if (!a) return true
      return Number(a.currentTime ?? 0) >= Number(a.effect?.getTiming().delay ?? 0)
    }
    function arrive() {
      const root = document.getElementById('__nuxt')
      if (!root) return
      // Scaled about the middle of the screen, not of the page: a long page (a large library's timeline is
      // millions of pixels tall) would otherwise be pushed tens of thousands of pixels out of view while it
      // arrives, leaving the screen empty.
      root.style.transformOrigin = `50% ${window.scrollY + window.innerHeight / 2}px`
      root.classList.add('appswitch')
      root.addEventListener(
        'animationend',
        () => {
          root.classList.remove('appswitch')
          root.style.transformOrigin = ''
        },
        { once: true },
      )
    }
    function end() {
      if (!shown) return
      const { splash, node, limit } = shown
      shown = null
      pending.clear()
      clearTimeout(limit)
      if (!drawn(splash)) {
        node.remove()
        return
      }
      splash.classList.add('is-leaving')
      arrive()
      setTimeout(() => node.remove(), EXIT_MS)
    }
    // A switch whose destination can already show itself needs no logo: forget it now, so nothing that
    // settles later can draw it.
    function disarm() {
      if (!armed || !pageReady || blocking.size) return
      clearTimeout(armed.timer)
      armed = null
      blocking.clear()
    }
    // Ready means: the page resolved and no registered work is left, checked in a later task so that
    // components rendered once earlier work settled (an app gate, then its gallery) have mounted and
    // registered theirs (Vue renders in microtasks). Not a frame: rendering can stall while timers run.
    let check: ReturnType<typeof setTimeout> | undefined
    function settle() {
      if (!shown || !pageReady || pending.size) return
      clearTimeout(check)
      check = setTimeout(() => {
        if (pageReady && !pending.size) end()
      }, 0)
    }
    function show(splash: HTMLElement, node: HTMLElement) {
      shown = { splash, node, limit: setTimeout(end, HOLD_LIMIT_MS) }
    }
    function ready() {
      pageReady = true
      disarm()
      settle()
    }

    // Start-up: the template's logo starts drawing 300 ms after it is first painted (CSS delay).
    if (wrapper && bootSplash) show(bootSplash, wrapper)
    nuxtApp.hook('app:suspense:resolve', ready)
    nuxtApp.hook('page:finish', ready)
    nuxtApp.hook('app:error', () => {
      pending.clear()
      blocking.clear()
      ready()
    })

    // Space switches: decided 300 ms after navigation starts, from the state of the destination.
    useRouter().beforeEach((to, from) => {
      if (!from.matched.length || shown || !template) return
      const target = spaceOf(to.path)
      if (!target || target === spaceOf(from.path)) return
      pageReady = false
      blocking.clear()
      if (armed) clearTimeout(armed.timer)
      armed = {
        target,
        timer: setTimeout(() => {
          armed = null
          if (pageReady && !blocking.size) return // the destination can show itself: no logo
          const splash = template.cloneNode(true) as HTMLElement
          splash.removeAttribute('data-boot')
          splash.setAttribute('data-space', target)
          document.body.appendChild(splash)
          show(splash, splash)
          for (const work of blocking) pending.add(work)
          blocking.clear()
          settle()
        }, SHOW_AFTER_MS),
      }
    })

    function track<T>(work: Promise<T>, set: Set<Promise<unknown>>) {
      set.add(work)
      const done = () => {
        pending.delete(work) // blocking work moves to `pending` when the logo is drawn
        blocking.delete(work)
        disarm()
        settle()
      }
      work.then(done, done)
      return work
    }

    return {
      provide: {
        // A shown logo stays while `work` runs (a page's first data); otherwise nothing. Returns `work`.
        splashHold<T>(work: Promise<T>): Promise<T> {
          return shown ? track(work, pending) : work
        },
        // The page cannot show anything until `work` settles (an app gate): a shown logo stays, and a
        // space switch still being decided counts the page as not ready. Returns `work`.
        splashBlock<T>(work: Promise<T>): Promise<T> {
          if (shown) return track(work, pending)
          if (armed) return track(work, blocking)
          return work
        },
      },
    }
  },
})
