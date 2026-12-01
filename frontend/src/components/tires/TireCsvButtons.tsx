import { useRef, type ChangeEvent, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { Download, Upload } from 'lucide-react'
import { toast } from 'sonner'
import { useImportTiresCSV } from '../../hooks/queries/useTires'
import { useDownloadExport } from '../../hooks/useDownloadExport'
import { getActionErrorMessage } from '../../utils/httpErrorHandler'
import { TIRE_IMPORT_KEYS, importCountSummary, importResultToast } from '../../utils/importSummary'
import { Button } from '../ui'

interface TireCsvButtonsProps {
  vin: string
}

/**
 * The tire list's CSV pair. Export writes every tire, retired ones too, in the
 * account's tread and pressure units; import puts each row into storage.
 */
export default function TireCsvButtons({ vin }: TireCsvButtonsProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const fileInputRef = useRef<HTMLInputElement>(null)
  const importMutation = useImportTiresCSV(vin)

  // No ?units, so the file follows the account's own units.
  const { exporting, run: handleExportCSV } = useDownloadExport(
    `/export/vehicles/${vin}/tires/csv`,
    'tires.csv',
    t('tireList.exportAction'),
  )

  const handleImportCSV = (event: ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0]
    if (!file) return

    const formData = new FormData()
    formData.append('file', file)
    formData.append('skip_duplicates', 'true')

    importMutation.mutate(formData, {
      onSuccess: (result) => {
        const { message, isError, duration } = importResultToast(
          result,
          t,
          importCountSummary(result, t, TIRE_IMPORT_KEYS),
          TIRE_IMPORT_KEYS,
        )
        if (isError) {
          toast.error(message, { duration })
        } else {
          toast.success(message, { duration })
        }
      },
      onError: (err) => {
        toast.error(getActionErrorMessage(err, t('tireList.importAction')))
      },
      onSettled: () => {
        // Clearing the input is what lets the same file be picked again.
        if (fileInputRef.current) {
          fileInputRef.current.value = ''
        }
      },
    })
  }

  return (
    <>
      <input ref={fileInputRef} type="file" accept=".csv" onChange={handleImportCSV} className="hidden" />
      <Button
        variant="secondary"
        size="sm"
        icon={Upload}
        onClick={() => fileInputRef.current?.click()}
        loading={importMutation.isPending}
        title={t('tireList.importFromCSV')}
      >
        {importMutation.isPending ? t('tireList.importing') : t('tireList.importCSV')}
      </Button>
      <Button
        variant="secondary"
        size="sm"
        icon={Download}
        onClick={() => void handleExportCSV()}
        loading={exporting}
        title={t('tireList.exportToCSV')}
      >
        {exporting ? t('tireList.exporting') : t('tireList.exportCSV')}
      </Button>
    </>
  )
}
