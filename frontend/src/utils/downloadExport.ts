import api from '../services/api'

/**
 * Fetches an export as a blob and saves it under the server's
 * Content-Disposition filename, or `fallbackFilename` when there isn't one.
 * Errors go to the caller, which owns the toast.
 */
export async function downloadExport(path: string, fallbackFilename: string): Promise<void> {
  const response = await api.get(path, { responseType: 'blob' })

  const contentDisposition: string | undefined = response.headers['content-disposition']
  const filenameMatch = contentDisposition?.match(/filename="(.+)"/)
  const filename = filenameMatch ? filenameMatch[1] : fallbackFilename

  const url = window.URL.createObjectURL(response.data)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  window.URL.revokeObjectURL(url)
  document.body.removeChild(a)
}
