import type { ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { Download, Upload } from 'lucide-react'
import { useImportTiresCSV } from '../../hooks/queries/useTires'
import { useCsvImportHandler } from '../../hooks/useCsvImportHandler'
import { useDownloadExport } from '../../hooks/useDownloadExport'
import { TIRE_IMPORT_KEYS, importCountSummary } from '../../utils/importSummary'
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
  const importMutation = useImportTiresCSV(vin)
  const { fileInputRef, openPicker, onFileChange } = useCsvImportHandler({
    send: importMutation.mutate,
    summarize: (result) => importCountSummary(result, t, TIRE_IMPORT_KEYS),
    listKeys: TIRE_IMPORT_KEYS,
    action: t('tireList.importAction'),
  })

  // No ?units, so the file follows the account's own units.
  const { exporting, run: handleExportCSV } = useDownloadExport(
    `/export/vehicles/${vin}/tires/csv`,
    'tires.csv',
    t('tireList.exportAction'),
  )

  return (
    <>
      <input ref={fileInputRef} type="file" accept=".csv" onChange={onFileChange} className="hidden" />
      <Button
        variant="secondary"
        size="sm"
        icon={Upload}
        onClick={openPicker}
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
