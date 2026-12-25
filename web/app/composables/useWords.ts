import type { Translatable, TextTranslation } from '~/utils/types'

// What people wrote, in the reader's language (D-216). The record keeps the original in its own fields and carries the
// server's translations as `i18n`. Screens and editors show `say(record, field)`; an editor goes through `useWording`,
// which sends the original back unless the person rewrote the text. Anything else that copies or sends a text uses the
// field itself, so an original is never replaced by its translation.
const fieldOf = (row: Translatable, field: string) => ((row as Record<string, unknown>)[field] as string | null | undefined) ?? ''

/** Every wording of some fields, to search in any language. */
export function everyWording(row: Translatable, ...fields: string[]) {
  return fields.flatMap((f) => [fieldOf(row, f), ...Object.values(row.i18n?.[f]?.text ?? {})]).join(' ')
}

/** The record as it is while a change is on its way: translations of what was just rewritten are gone. */
export function withoutStale<T extends Translatable>(row: T, changed: object): T {
  if (!row.i18n) return row
  const i18n = Object.fromEntries(Object.entries(row.i18n).filter(([f]) => !(f in changed)))
  return { ...row, i18n }
}

export function useWords() {
  const { locale } = useI18n()
  const { session } = useSession()
  const lang = computed(() => (session.value?.translate ? locale.value.slice(0, 2) : ''))
  const translation = (row: Translatable | null | undefined, field: string): TextTranslation | null => (lang.value && row?.i18n?.[field]) || null
  /** The field in the reader's language, or as it was written. */
  const say = (row: Translatable | null | undefined, field: string): string => (row ? translation(row, field)?.text[lang.value] ?? fieldOf(row, field) : '')
  /** Is what `say` gives another wording than the original? */
  const isTranslated = (row: Translatable | null | undefined, field: string) => !!row && say(row, field) !== fieldOf(row, field)
  const language = (code: string | null) => {
    if (!code || code === 'other') return null
    return new Intl.DisplayNames([locale.value], { type: 'language' }).of(code) ?? code
  }
  return { lang, say, isTranslated, translation, language }
}

export type Wording = ReturnType<typeof useWording>

/** One text of a record in an editor: read in this language, and sent back as it was written unless it was rewritten. */
export function useWording(row: () => Translatable | null | undefined, field: string, text: Ref<string>) {
  const { say } = useWords()
  const source = ref(false) // the original is in the field, not its translation
  const base = shallowRef({ shown: '', original: '' })
  const touched = computed(() => text.value.trim() !== base.value.shown.trim())
  /** Puts the record's text in the field, in this language or as it was written. */
  function fill(asWritten = false) {
    const r = row()
    const original = r ? fieldOf(r, field) : ''
    source.value = asWritten
    base.value = { shown: asWritten ? original : say(r, field), original }
    text.value = base.value.shown
  }
  // A translation that arrives, or another person's change, shows unless this field is being written in.
  watch(() => [say(row(), field), row() ? fieldOf(row()!, field) : ''].join('\n'), () => touched.value || fill(source.value))
  /** What to send. */
  const written = () => (touched.value ? text.value.trim() : base.value.original)
  /** The text was sent: it is the original now. */
  function sent(now: string) {
    source.value = false
    base.value = { shown: now, original: now }
    text.value = now
  }
  // Rewriting a translation makes a new original.
  const replaces = computed(() => touched.value && !!text.value.trim() && base.value.shown !== base.value.original)
  return reactive({ fill, written, sent, touched, source, replaces })
}
