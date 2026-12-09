import { isProblem } from '~/utils/problem'

// Turns an API problem into a sentence for the user; `known` maps page-specific codes to messages.
export function useErrorText() {
  const { t } = useI18n()
  return (error: unknown, known: Record<string, string> = {}): string => {
    if (!isProblem(error)) return t('common.unexpected')
    if (known[error.code]) return known[error.code]!
    if (error.code === 'network_error') return t('common.networkError')
    if (error.code === 'rate_limited' || error.status === 429) return t('common.rateLimited')
    if (error.code === 'weak_password') {
      const min = error.extra.min_length
      return typeof min === 'number' ? t('password.minLength', { count: min }) : t('password.weak')
    }
    if (error.status >= 500 || error.status === 0) return t('common.unavailable')
    return t('common.unexpected')
  }
}
