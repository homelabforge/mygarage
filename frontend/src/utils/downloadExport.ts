import api from '../services/api'
import { todayInHousehold } from '../constants/i18n'

/** For the downloads that aren't a plain export. */
export type DownloadOptions = {
  /** Query params, handed to axios as-is; it leaves out an undefined one. */
  params?: Record<string, string | number | undefined>
  /** Always save under the name the caller gives, whatever the server calls the file. */
  ignoreServerFilename?: boolean
}

/** The filename in a Content-Disposition header, quoted or bare, if there is one. */
function serverFilenameOf(contentDisposition: string | undefined): string | undefined {
  const match = contentDisposition?.match(/filename=(?:"([^"]+)"|([^;\s]+))/)
  return match?.[1] ?? match?.[2]
}

/** Today in the household's zone as YYYYMMDD, how the server dates its files. */
export function householdDateStamp(): string {
  return todayInHousehold().replaceAll('-', '')
}

/**
 * Fetches a file as a blob and saves it under the server's
 * Content-Disposition filename, or `filename` when there isn't one.
 * Errors go to the caller, which owns the toast.
 */
export async function downloadExport(path: string, filename: string, options: DownloadOptions = {}): Promise<void> {
  const { params, ignoreServerFilename = false } = options
  const response = await api.get(path, params ? { responseType: 'blob', params } : { responseType: 'blob' })

  const serverFilename = ignoreServerFilename ? undefined : serverFilenameOf(response.headers['content-disposition'])
  const savedAs = serverFilename ?? filename

  const url = window.URL.createObjectURL(response.data)
  const a = document.createElement('a')
  a.href = url
  a.download = savedAs
  document.body.appendChild(a)
  a.click()
  window.URL.revokeObjectURL(url)
  document.body.removeChild(a)
}
