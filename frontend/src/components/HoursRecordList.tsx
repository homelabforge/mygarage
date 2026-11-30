import { useState, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { formatDateForDisplay } from '../utils/dateUtils'
import { formatHours } from '../utils/hoursFormat'
import { Clock, Plus, Edit, Trash2, Download, Upload } from 'lucide-react'
import { toast } from 'sonner'
import type { HoursRecord } from '../types/hours'
import { useHoursRecords, useDeleteHoursRecord, useImportHoursCSV } from '../hooks/queries/useHoursRecords'
import { downloadExport } from '../utils/downloadExport'
import { getActionErrorMessage } from '../utils/httpErrorHandler'
import { importToastDuration, listMessages } from '../utils/importSummary'
import { readingSourceLabel } from '../utils/readingSource'
import { Button, IconButton, Card, Mono, DataTable, EmptyState, useConfirm } from './ui'
import type { DataTableColumn } from './ui'

interface HoursRecordListProps {
  vin: string
  onAddClick: () => void
  onEditClick: (record: HoursRecord) => void
}

/**
 * Engine-hours analog of OdometerRecordList. Engine hours are dimensionless
 * -- no UnitFormatter/UnitPreference conversion anywhere, unlike odometer_km
 * -- so values are formatted directly as "{n} hr" (same fixed, untranslated
 * unit symbol convention as FuelRecordForm/ServiceVisitList's engine_hours
 * fields).
 */
export default function HoursRecordList({ vin, onAddClick, onEditClick }: HoursRecordListProps) {
  const { t } = useTranslation('vehicles')
  const confirm = useConfirm()
  const [exporting, setExporting] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const { data, isLoading, error } = useHoursRecords(vin)
  const deleteMutation = useDeleteHoursRecord(vin)
  const importMutation = useImportHoursCSV(vin)

  const records = data?.records ?? []
  const latestEngineHours = data?.latest_engine_hours != null
    ? (typeof data.latest_engine_hours === 'string' ? parseFloat(data.latest_engine_hours) : data.latest_engine_hours)
    : null

  // Hours have no unit, so unlike the odometer CSV the file reads the same for everyone.
  const handleExportCSV = async (): Promise<void> => {
    setExporting(true)
    try {
      await downloadExport(`/export/vehicles/${vin}/hours/csv`, 'hours_records.csv')
    } catch (err) {
      toast.error(getActionErrorMessage(err, t('hoursList.exportAction')))
    } finally {
      setExporting(false)
    }
  }

  const handleImportClick = (): void => {
    fileInputRef.current?.click()
  }

  const handleImportCSV = (event: React.ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0]
    if (!file) return

    const formData = new FormData()
    formData.append('file', file)
    formData.append('skip_duplicates', 'true')

    importMutation.mutate(formData, {
      onSuccess: (result) => {
        // One key per clause so translators can inflect each count.
        const parts = [t('hoursList.importImported', { count: result.success_count })]
        if (result.skipped_count > 0) {
          parts.push(t('hoursList.importSkipped', { count: result.skipped_count }))
        }
        if (result.error_count > 0) {
          parts.push(t('hoursList.importErrored', { count: result.error_count }))
        }
        let message = t('hoursList.importCompleted', { summary: parts.join(', ') })
        // Errors then warnings, five of each at most. Backend strings go in as-is.
        const errors = result.errors ?? []
        const warnings = result.warnings ?? []
        if (errors.length > 0) {
          message = `${message} - ${t('hoursList.importErrorsLabel')}: ${listMessages(errors, t, ', ')}`
        }
        if (warnings.length > 0) {
          message = `${message} - ${t('hoursList.importWarningsLabel')}: ${listMessages(warnings, t, ', ')}`
        }

        const options = { duration: importToastDuration(errors, warnings) }
        if (errors.length > 0) {
          toast.error(message, options)
        } else {
          toast.success(message, options)
        }
      },
      onError: (err) => {
        toast.error(getActionErrorMessage(err, t('hoursList.importAction')))
      },
      onSettled: () => {
        // Clearing the input is what lets the same file be picked again.
        if (fileInputRef.current) {
          fileInputRef.current.value = ''
        }
      },
    })
  }

  const handleDelete = async (recordId: number): Promise<void> => {
    if (!(await confirm({ message: t('hoursList.confirmDelete'), confirmLabel: t('common:delete') }))) {
      return
    }

    deleteMutation.mutate(recordId, {
      onError: (err) => {
        toast.error(getActionErrorMessage(err, t('hoursList.deleteAction')))
      },
    })
  }

  const formatDate = (dateString: string) => {
    return formatDateForDisplay(dateString)
  }

  const columns: DataTableColumn<HoursRecord>[] = [
    { id: 'date', header: t('hoursList.date'), mono: true, render: (r) => formatDate(r.date) },
    {
      id: 'engine_hours',
      header: t('common:engineHours'),
      align: 'right',
      render: (r) => <Mono>{formatHours(r.engine_hours)}</Mono>,
    },
    { id: 'notes', header: t('hoursList.notes'), render: (r) => (r.notes ? r.notes : <span className="text-text-mute">-</span>) },
    { id: 'source', header: t('hoursList.source'), render: (r) => readingSourceLabel(r.source, t) },
    {
      id: 'actions',
      header: t('hoursList.actions'),
      align: 'right',
      render: (r) => (
        <div className="flex justify-end gap-2">
          <IconButton icon={Edit} label={t('common:edit')} variant="ghost" size="sm" onClick={() => onEditClick(r)} />
          <IconButton
            icon={Trash2}
            label={t('common:delete')}
            variant="danger"
            size="sm"
            disabled={deleteMutation.isPending && deleteMutation.variables === r.id}
            onClick={() => void handleDelete(r.id)}
          />
        </div>
      ),
    },
  ]

  if (isLoading) {
    return (
      <div className="flex justify-center items-center min-h-[200px]">
        <div className="text-text-mute">{t('hoursList.loading')}</div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="bg-danger/10 border border-danger rounded-lg p-4">
        <p className="text-danger">{getActionErrorMessage(error, t('hoursList.loadAction'))}</p>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* Stacks and wraps on a phone, so the page never widens. */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-2">
          <Clock aria-hidden="true" className="w-5 h-5 text-text-mute" />
          <h3 className="text-lg font-semibold text-text">{t('hoursList.title')}</h3>
          <span className="text-sm text-text-mute">({t('hoursList.recordCount', { count: records.length })})</span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input ref={fileInputRef} type="file" accept=".csv" onChange={handleImportCSV} className="hidden" />
          <Button variant="secondary" icon={Upload} onClick={handleImportClick} loading={importMutation.isPending} title={t('hoursList.importFromCSV')}>
            {importMutation.isPending ? t('hoursList.importing') : t('hoursList.importCSV')}
          </Button>
          {records.length > 0 && (
            <Button variant="secondary" icon={Download} onClick={() => void handleExportCSV()} loading={exporting} title={t('hoursList.exportToCSV')}>
              {exporting ? t('hoursList.exporting') : t('hoursList.exportCSV')}
            </Button>
          )}
          <Button variant="primary" icon={Plus} onClick={onAddClick}>{t('hoursList.addReading')}</Button>
        </div>
      </div>

      {latestEngineHours !== null && (
        <Card padding="sm">
          <div className="flex items-center gap-3">
            <div className="rounded-full bg-(--accent-soft) p-3">
              <Clock aria-hidden="true" className="w-6 h-6 text-(--accent-fg)" />
            </div>
            <div>
              <p className="text-sm text-text-mute">{t('hoursList.latestReading')}</p>
              <Mono size="2xl" weight="bold">{formatHours(latestEngineHours)}</Mono>
            </div>
          </div>
        </Card>
      )}

      {records.length === 0 ? (
        <EmptyState
          icon={Clock}
          title={t('hoursList.noRecords')}
          description={t('hoursList.noRecordsDesc')}
          action={<Button variant="primary" icon={Plus} onClick={onAddClick}>{t('hoursList.addFirstReading')}</Button>}
        />
      ) : (
        <Card padding="none">
          <DataTable caption={t('hoursList.tableCaption')} columns={columns} rows={records} rowKey={(r) => String(r.id)} />
        </Card>
      )}
    </div>
  )
}
