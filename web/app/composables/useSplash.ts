// The animated logo (plugins/splash.client.ts) and a page's loading:
// - `hold(work)`: the page's first data. A logo already on screen (start-up, or a space switch whose
//   destination was not ready) stays until it has arrived; it never brings the logo on screen itself, as
//   the page shows its own loading state for it.
// - `block(work)`: the page has nothing to show until `work` settles (an app gate). A space switch to
//   this page shows the logo if it is still running after 300 ms.
export function useSplash() {
  const nuxtApp = useNuxtApp()
  return {
    hold: <T>(work: Promise<T>): Promise<T> => nuxtApp.$splashHold(work),
    block: <T>(work: Promise<T>): Promise<T> => nuxtApp.$splashBlock(work),
  }
}
