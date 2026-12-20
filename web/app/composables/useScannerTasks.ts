import type { ScannerTask } from '~/utils/types'

// Administrator tasks run by the scanner worker (discovery, probe, test scan): started, then followed until done.
export function useScannerTasks() {
  const api = useApi()
  async function run(path: string, body: Record<string, unknown> = {}, timeoutMs = 150_000): Promise<ScannerTask> {
    const { id } = await api.post<{ id: string }>(path, body)
    const deadline = Date.now() + timeoutMs
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 1000))
      const t = await api.get<ScannerTask>(`/admin/scanner-tasks/${id}`)
      if (t.state === 'done' || t.state === 'failed') return t
    }
    return { id, kind: 'probe', state: 'failed', result: { error: 'timeout' } }
  }
  return { run }
}
