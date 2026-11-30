import { useState } from 'react'
import { toast } from 'sonner'
import { downloadExport, type DownloadOptions } from '../utils/downloadExport'
import { getActionErrorMessage } from '../utils/httpErrorHandler'

/** A download button's busy flag and its click handler. */
export type DownloadExport = {
  exporting: boolean
  /** Resolves true once the file's saved; a failure toasts and resolves false. */
  run: () => Promise<boolean>
}

/**
 * One download button's worth of state: fetch `path`, save it, and toast a
 * failure with `action` (the caller's translated "export"/"download" label).
 */
export function useDownloadExport(path: string, filename: string, action: string, options?: DownloadOptions): DownloadExport {
  const [exporting, setExporting] = useState(false)

  const run = async (): Promise<boolean> => {
    setExporting(true)
    try {
      await downloadExport(path, filename, options)
      return true
    } catch (err) {
      toast.error(getActionErrorMessage(err, action))
      return false
    } finally {
      setExporting(false)
    }
  }

  return { exporting, run }
}
