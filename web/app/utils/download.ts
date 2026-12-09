// Starts a browser download from a signed link (the server sends Content-Disposition: attachment),
// without leaving the page: the `download` attribute (same-origin links) makes it a download, not a
// navigation, so the page is not told it is being left. The server's file name is kept.
export function startDownload(url: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = ''
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
}

export type ArchiveLink = { url: string; expires_at: number; count: number; size: number }
