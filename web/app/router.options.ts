import type { RouterConfig } from '@nuxt/schema'

// Back and forward return to where the page was. Galleries are virtualised and get their height only once
// their data has arrived, so the saved position is restored when the page is tall enough (or after 3 s).
export default <RouterConfig>{
  scrollBehavior(to, from, saved) {
    if (saved) {
      return new Promise((resolve) => {
        const started = Date.now()
        const attempt = () => {
          const tall = document.documentElement.scrollHeight >= saved.top + window.innerHeight * 0.5
          if (tall || Date.now() - started > 3000) resolve(saved)
          else setTimeout(attempt, 50)
        }
        attempt()
      })
    }
    // Same page, other parameters: new search results start at the top; other pages stay where they are.
    if (to.path === from.path) return to.path === '/lens/search' ? { top: 0 } : false
    return { top: 0 }
  },
}
