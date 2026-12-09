// "Reduce motion" (Settings > Preferences) is a choice of this device, like the system setting it adds to:
// stored locally and applied as a class on <html> before the app renders (main.css shortens animations).
export const MOTION_KEY = 'cloudy-reduce-motion'
export default defineNuxtPlugin(() => {
  document.documentElement.classList.toggle('reduce-motion', localStorage.getItem(MOTION_KEY) === '1')
})
