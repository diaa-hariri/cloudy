// Apple keyboards show ⌘ where others show Ctrl. `navigator.platform` is deprecated: the client hint first,
// then the user agent (iPadOS reports itself as a Mac, which has the same keys).
export function usesAppleKeys(): boolean {
  if (!import.meta.client) return false
  const hint = (navigator as Navigator & { userAgentData?: { platform?: string } }).userAgentData?.platform
  return /mac|ios/i.test(hint ?? '') || /Mac|iPhone|iPad/.test(navigator.userAgent)
}
