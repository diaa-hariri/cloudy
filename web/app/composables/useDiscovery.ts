// The server's public discovery document (version, open registration), fetched once per page load and shared by the
// sign-in layout and pages. Failure leaves it null: sign-in still works without it.
export interface Discovery {
  version: string
  registration: { open: boolean }
  // Missing on servers before 1.1.1: treated as "no e-mail" (the honest default).
  capabilities?: { account_email?: boolean }
}

let pending: Promise<Discovery | null> | null = null

export function useDiscovery() {
  const discovery = useState<Discovery | null>('cloudy-discovery', () => null)
  const api = useApi()
  function load(): Promise<Discovery | null> {
    if (discovery.value) return Promise.resolve(discovery.value)
    pending ??= api
      .get<Discovery>('/discovery')
      .then((d) => (discovery.value = d))
      .catch(() => {
        pending = null
        return null
      })
    return pending
  }
  return { discovery, load }
}
