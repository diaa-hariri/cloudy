import type { NavItem } from '~/utils/types'

// Whether a navigation item is the current page (sidebar and phone tab bar).
export function isActive(item: NavItem, path: string) {
  if (item.current !== undefined) return item.current
  if (item.also?.some((p) => path.startsWith(p))) return true
  return item.exact ? path === item.to : path === item.to || path.startsWith(item.to + '/')
}
