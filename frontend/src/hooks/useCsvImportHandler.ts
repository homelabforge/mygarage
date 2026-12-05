import { useRef, type ChangeEvent, type RefObject } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { getActionErrorMessage } from '../utils/httpErrorHandler'
import { importResultToast, type CsvImportListKeys, type CsvImportResult } from '../utils/importSummary'

/** What a list hands its import mutation alongside the form. */
export type CsvImportCallbacks<R extends CsvImportResult> = {
  onSuccess: (result: R) => void
  onError: (err: unknown) => void
  onSettled: () => void
}

export type CsvImportOptions<R extends CsvImportResult> = {
  /** Hands the form to the list's import mutation, with these callbacks. */
  send: (formData: FormData, callbacks: CsvImportCallbacks<R>) => void
  /** The toast's count line for one result. */
  summarize: (result: R) => string
  /** The keys that hang the errors and warnings off the count line. */
  listKeys: CsvImportListKeys
  /** The translated action an upload failure names, e.g. "import tires". */
  action: string
}

export type CsvImportHandler = {
  /** For the list's hidden file input. */
  fileInputRef: RefObject<HTMLInputElement | null>
  /** Opens the file picker. */
  openPicker: () => void
  /** Empties the picker, so the same file can be picked again. */
  clearPicker: () => void
  /** Posts one file with skip_duplicates on, plus any extra form fields. */
  post: (file: File, fields?: Record<string, string>) => void
  /** The input's onChange: posts whatever was picked. */
  onFileChange: (event: ChangeEvent<HTMLInputElement>) => void
}

/**
 * One list's CSV import: the picker, the post, the result toast and the
 * failure toast. Every list's Import CSV button runs through here, so they
 * all say the same things the same way.
 */
export function useCsvImportHandler<R extends CsvImportResult>({
  send,
  summarize,
  listKeys,
  action,
}: CsvImportOptions<R>): CsvImportHandler {
  // The lists keep their import keys in vehicles, so the toast reads them from there.
  const { t } = useTranslation('vehicles')
  const fileInputRef = useRef<HTMLInputElement>(null)

  const openPicker = (): void => {
    fileInputRef.current?.click()
  }

  const clearPicker = (): void => {
    if (fileInputRef.current) {
      fileInputRef.current.value = ''
    }
  }

  const post = (file: File, fields?: Record<string, string>): void => {
    const formData = new FormData()
    formData.append('file', file)
    formData.append('skip_duplicates', 'true')
    for (const [name, value] of Object.entries(fields ?? {})) {
      formData.append(name, value)
    }

    send(formData, {
      onSuccess: (result) => {
        const { message, isError, duration } = importResultToast(result, t, summarize(result), listKeys)
        if (isError) {
          toast.error(message, { duration })
        } else {
          toast.success(message, { duration })
        }
      },
      onError: (err) => {
        toast.error(getActionErrorMessage(err, action))
      },
      onSettled: clearPicker,
    })
  }

  const onFileChange = (event: ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0]
    if (!file) return
    post(file)
  }

  return { fileInputRef, openPicker, clearPicker, post, onFileChange }
}
