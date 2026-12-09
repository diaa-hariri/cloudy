import { isProblem } from '~/utils/problem'

// Loads admin data and recognises the "administrator without 2FA" refusal, which gets its own screen.
export function useAdminData<T>(loader: () => Promise<T>) {
  const errorText = useErrorText()
  const data = ref<T | null>(null) as Ref<T | null>
  const error = ref<string | null>(null)
  const needsTwoFactor = ref(false)
  const loading = ref(false)
  async function reload() {
    loading.value = true
    error.value = null
    try {
      data.value = await loader()
    } catch (e) {
      if (isProblem(e) && e.code === 'two_factor_required') needsTwoFactor.value = true
      else error.value = errorText(e)
    } finally {
      loading.value = false
    }
  }
  onMounted(reload)
  return { data, error, needsTwoFactor, loading, reload }
}
