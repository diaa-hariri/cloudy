import { arabicPlural, frenchPlural } from './plurals'

export default defineI18nConfig(() => ({
  pluralRules: { ar: arabicPlural, fr: frenchPlural },
}))
