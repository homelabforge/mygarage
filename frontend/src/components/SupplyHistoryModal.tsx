import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { TFunction } from 'i18next'
import { useForm } from 'react-hook-form'
import { AlertTriangle, Download, FileX, History, Plus, Trash2, Upload } from 'lucide-react'
import { toast } from 'sonner'
import {
  useSupplyHistory,
  useAddPurchase,
  useDeletePurchase,
  useAddAdjustment,
  useDeleteAdjustment,
  useUploadReceipt,
  useDeleteReceipt,
} from '@/hooks/queries/useSupplies'
import { useAddressBookEntries } from '@/hooks/queries/useAddressBook'
import { useUnitPreference } from '@/hooks/useUnitPreference'
import { useCurrencyPreference } from '@/hooks/useCurrencyPreference'
import { useDownloadExport } from '@/hooks/useDownloadExport'
import {
  costDecimals,
  displayDecimals,
  formatSupplyAmount,
  formatSupplyQuantity,
  supplyDisplayUnit,
  toCanonical,
  toDisplay,
  unitCostToDisplay,
  unitLabel,
  type SupplyUnit,
} from '@/utils/supplyUnits'
import { formatDateForDisplay, formatDateForInput } from '@/utils/dateUtils'
import { FormError } from '@/components/FormError'
import FormModalWrapper from '@/components/FormModalWrapper'
import CurrencyInput from '@/components/common/CurrencyInput'
import { Badge, NumberInput, Select, registerDecimal, useConfirm } from '@/components/ui'
import type { Supply } from '@/types/supplies'
import type { AddressBookEntry } from '@/types/addressBook'
import type { components } from '@/types/api.generated'
import { getActiveLocale } from '@/constants/i18n'
import { applyServerErrors, type FieldUnits } from '@/utils/apiFormErrors'
import { getActionErrorMessage, actionErrorMessage } from '@/utils/httpErrorHandler'
import { ATTACHMENT_ACCEPT, attachmentProblem, normalizedAttachment } from '@/utils/attachmentFile'
import { uploadMaxBytes, uploadMaxMb } from '@/utils/uploadLimits'
import { usePublicSettings } from '@/hooks/queries/usePublicSettings'
import { moneyError } from '@/schemas/shared'
import { withUnitSession } from '@/contexts/UnitSession'

type SupplyLedgerEntry = components['schemas']['SupplyLedgerEntry']

interface SupplyHistoryModalProps {
  supply: Supply
  onClose: () => void
  /** Opens the modal with that log form already expanded (card quick actions). */
  initialForm?: 'purchase' | 'adjustment'
}


/** The receipt hint: the types, and the size once the server's cap is known. */
function receiptFormats(t: TFunction, maxMb: number | null): string {
  return maxMb === null
    ? t('vehicles:serviceVisitAttachmentUpload.supportedFormatsNoSize')
    : t('vehicles:serviceVisitAttachmentUpload.supportedFormats', { size: maxMb })
}

function formatQuantity(raw: string, unit: SupplyUnit): string {
  return formatSupplyQuantity(Number(raw), unit, getActiveLocale())
}

function formatSignedQuantity(raw: string, unit: SupplyUnit): string {
  const value = Number(raw)
  const label = unitLabel(unit)
  const magnitude = formatSupplyAmount(Math.abs(value), unit, getActiveLocale())
  const sign = value < 0 ? '-' : '+'
  return `${sign}${magnitude}${label ? ` ${label}` : ''}`
}

function SupplyHistoryModal({ supply, onClose, initialForm }: SupplyHistoryModalProps) {
  const { t } = useTranslation('common')
  const { system } = useUnitPreference()
  // Resolve once; everything below reads the token, never `system`.
  const unit = supplyDisplayUnit(supply, system)
  const { formatCurrency } = useCurrencyPreference()
  const { data, isLoading, error } = useSupplyHistory(supply.id)

  // Which inline "log" form is expanded. A single field instead of two
  // independent booleans so only one can be open at a time.
  const [activeForm, setActiveForm] = useState<'purchase' | 'adjustment' | null>(initialForm ?? null)

  const entries = data?.entries ?? []
  const onHand = data?.on_hand ?? supply.on_hand
  const avgUnitCost = unitCostToDisplay(data?.avg_unit_cost ?? supply.avg_unit_cost, unit)
  const costUnit = unitLabel(unit)

  return (
    <FormModalWrapper
      title={t('supplies.history.title', { name: supply.name })}
      onClose={onClose}
      width="lg"
      icon={History}
    >
      <div className="space-y-6">
        <div className="grid grid-cols-2 gap-4">
          <div className="bg-garage-bg border border-garage-border rounded-lg p-3">
            <div className="text-xs text-garage-text-muted">{t('supplies.onHand')}</div>
            <div className="text-lg font-semibold text-garage-text">{formatQuantity(onHand, unit)}</div>
          </div>
          <div className="bg-garage-bg border border-garage-border rounded-lg p-3">
            <div className="text-xs text-garage-text-muted">
              {costUnit ? t('supplies.avgCostPerUnit', { unit: costUnit }) : t('supplies.avgUnitCost')}
            </div>
            <div className="text-lg font-semibold text-garage-text">{formatCurrency(avgUnitCost, { fractionDigits: costDecimals(unit) })}</div>
          </div>
        </div>

        {error && (
          <div className="flex items-start gap-2 p-3 bg-danger/10 border border-danger/20 rounded-md">
            <AlertTriangle className="w-4 h-4 text-danger flex-shrink-0 mt-0.5" />
            <p className="text-sm text-danger">
              {getActionErrorMessage(error, t('supplies.history.loadAction'))}
            </p>
          </div>
        )}

        <div>
          <h3 className="text-sm font-semibold text-garage-text mb-2">{t('supplies.history.ledger')}</h3>
          {isLoading ? (
            <div className="text-center py-6 text-garage-text-muted text-sm">{t('supplies.history.loading')}</div>
          ) : entries.length === 0 ? (
            <div className="text-center py-6 text-garage-text-muted text-sm">{t('supplies.history.empty')}</div>
          ) : (
            <div className="space-y-2">
              {entries.map((entry) =>
                entry.entry_type === 'purchase' ? (
                  <PurchaseRow key={`purchase-${entry.id}`} entry={entry} supply={supply} unit={unit} />
                ) : (
                  <UsageRow key={`usage-${entry.id}`} entry={entry} supply={supply} unit={unit} />
                )
              )}
            </div>
          )}
          {entries.some((entry) => entry.cost_estimated) && (
            <p className="text-xs text-garage-text-muted mt-2">{t('supplies.estimatedHint')}</p>
          )}
        </div>

        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            onClick={() => setActiveForm((v) => (v === 'purchase' ? null : 'purchase'))}
            className="flex items-center gap-2 px-4 py-2 btn btn-primary rounded-lg"
          >
            <Plus className="w-4 h-4" />
            {t('supplies.history.logPurchase')}
          </button>
          <button
            type="button"
            onClick={() => setActiveForm((v) => (v === 'adjustment' ? null : 'adjustment'))}
            className="flex items-center gap-2 px-4 py-2 btn btn-secondary rounded-lg"
          >
            <Plus className="w-4 h-4" />
            {t('supplies.history.logAdjustment')}
          </button>
        </div>

        {activeForm === 'purchase' && (
          <PurchaseForm supply={supply} unit={unit} onDone={() => setActiveForm(null)} />
        )}
        {activeForm === 'adjustment' && (
          <AdjustmentForm supply={supply} unit={unit} onDone={() => setActiveForm(null)} />
        )}
      </div>
    </FormModalWrapper>
  )
}

// ---------------------------------------------------------------------------
// Ledger rows. Each owns its own mutations (mirrors how SupplyForm/
// DEFRecordForm own their create/update mutations locally) rather than
// threading hoisted mutations + per-row pending flags down as props.
// ---------------------------------------------------------------------------

interface LedgerRowProps {
  entry: SupplyLedgerEntry
  supply: Supply
  unit: SupplyUnit
}

function PurchaseRow({ entry, supply, unit }: LedgerRowProps) {
  const { t } = useTranslation('common')
  const confirm = useConfirm()
  const { formatCurrency } = useCurrencyPreference()
  const deletePurchase = useDeletePurchase(supply.id)
  const deleteReceipt = useDeleteReceipt(supply.id)
  const uploadReceipt = useUploadReceipt(supply.id)
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const inputId = `receipt-upload-${entry.id}`
  const hintId = `receipt-upload-hint-${entry.id}`
  const publicSettings = usePublicSettings()
  const formats = receiptFormats(t, uploadMaxMb(publicSettings))

  // The receipt's name comes from its purchase, never from the server.
  const ext = entry.receipt?.file_type?.split('/')[1] ?? 'bin'
  const { exporting: downloading, run: handleDownload } = useDownloadExport(
    `/supplies/${supply.id}/purchases/${entry.id}/receipt`,
    `receipt-${entry.id}.${ext}`,
    t('supplies.history.downloadAction'),
    { ignoreServerFilename: true },
  )

  const handleDeletePurchase = async (): Promise<void> => {
    if (!(await confirm({ message: t('supplies.history.confirmDeletePurchase'), confirmLabel: t('common:delete') }))) return
    deletePurchase.mutate(entry.id, {
      onSuccess: () => toast.success(t('supplies.history.purchaseDeleted')),
      onError: (err) => toast.error(getActionErrorMessage(err, t('supplies.history.purchaseDeleteAction'))),
    })
  }

  const handleDeleteReceipt = async (): Promise<void> => {
    if (!(await confirm({ message: t('supplies.history.confirmDeleteReceipt'), confirmLabel: t('common:delete') }))) return
    deleteReceipt.mutate(entry.id, {
      onSuccess: () => toast.success(t('supplies.history.receiptDeleted')),
      onError: (err) => toast.error(getActionErrorMessage(err, t('supplies.history.receiptDeleteAction'))),
    })
  }

  const handleReceiptPick = (picked: File | undefined): void => {
    const problem = picked ? attachmentProblem(picked, t, uploadMaxBytes(publicSettings)) : null
    if (picked && problem) toast.error(problem, { description: picked.name })
    setSelectedFile(picked && !problem ? normalizedAttachment(picked) : null)
    // Cleared so the same file can be picked again after a refusal.
    if (problem && fileInputRef.current) fileInputRef.current.value = ''
  }

  const handleUploadClick = () => {
    if (!selectedFile) return
    const formData = new FormData()
    formData.append('file', selectedFile)
    uploadReceipt.mutate(
      { purchaseId: entry.id, formData },
      {
        onSuccess: () => toast.success(t('supplies.history.receiptUploaded')),
        onError: (err) => toast.error(getActionErrorMessage(err, t('supplies.history.receiptUploadAction'))),
      }
    )
    setSelectedFile(null)
    if (fileInputRef.current) fileInputRef.current.value = ''
  }

  return (
    <div className="flex items-center justify-between gap-3 p-3 bg-garage-bg border border-garage-border rounded-md">
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 text-sm">
          <span className="font-medium text-garage-text">{formatDateForDisplay(entry.ledger_date)}</span>
          <span className="text-xs px-1.5 py-0.5 rounded bg-success/10 text-success">
            {t('supplies.history.purchase')}
          </span>
        </div>
        <div className="text-xs text-garage-text-muted mt-0.5">
          {formatSignedQuantity(entry.quantity, unit)}
          {' · '}
          {t('supplies.history.balance')}: {formatQuantity(entry.running_balance, unit)}
          {' · '}
          {formatCurrency(entry.cost)}
        </div>
      </div>

      <div className="flex items-center gap-1 flex-shrink-0">
        {entry.receipt ? (
          <>
            <button
              type="button"
              onClick={handleDownload}
              disabled={downloading}
              className="p-1.5 text-(--accent-fg) hover:bg-primary/10 rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              aria-label={t('supplies.history.downloadReceipt')}
              title={t('supplies.history.downloadReceipt')}
            >
              <Download className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => void handleDeleteReceipt()}
              disabled={deleteReceipt.isPending}
              className="p-1.5 text-garage-text-muted hover:text-danger rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              aria-label={t('supplies.history.deleteReceipt')}
              title={t('supplies.history.deleteReceipt')}
            >
              <FileX className="w-4 h-4" />
            </button>
          </>
        ) : (
          <>
            <input
              ref={fileInputRef}
              type="file"
              id={inputId}
              accept={ATTACHMENT_ACCEPT}
              className="hidden"
              onChange={(e) => handleReceiptPick(e.target.files?.[0])}
            />
            {/* A real button, so a keyboard reaches it, and the types are its description, not just a tooltip. */}
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="p-1.5 text-garage-text-muted hover:text-(--accent-fg) rounded transition-colors cursor-pointer"
              aria-label={t('supplies.history.chooseReceipt')}
              aria-describedby={hintId}
              title={t('supplies.history.chooseReceiptTitle', { label: t('supplies.history.chooseReceipt'), formats })}
            >
              <Upload className="w-4 h-4" />
            </button>
            <span id={hintId} className="sr-only">
              {formats}
            </span>
            {selectedFile && (
              <button
                type="button"
                onClick={handleUploadClick}
                disabled={uploadReceipt.isPending}
                className="text-xs px-2 py-1 btn btn-primary rounded disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {t('supplies.history.uploadReceipt')}
              </button>
            )}
          </>
        )}
        <button
          type="button"
          onClick={() => void handleDeletePurchase()}
          disabled={deletePurchase.isPending}
          className="p-1.5 text-garage-text-muted hover:text-danger rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          aria-label={t('supplies.history.deletePurchase')}
          title={t('supplies.history.deletePurchase')}
        >
          <Trash2 className="w-4 h-4" />
        </button>
      </div>
    </div>
  )
}

function UsageRow({ entry, supply, unit }: LedgerRowProps) {
  const { t } = useTranslation('common')
  const confirm = useConfirm()
  const { formatCurrency } = useCurrencyPreference()
  const deleteAdjustment = useDeleteAdjustment(supply.id)
  const isJob = entry.service_visit_id != null
  // Job usages show the visit date as a plain label, not a link to the
  // owning vehicle (the supply itself isn't scoped to a single vehicle).
  const isStandaloneAdjustment = entry.service_line_item_id == null

  const handleDeleteAdjustment = async (): Promise<void> => {
    if (!(await confirm({ message: t('supplies.history.confirmDeleteAdjustment'), confirmLabel: t('common:delete') }))) return
    deleteAdjustment.mutate(entry.id, {
      onSuccess: () => toast.success(t('supplies.history.adjustmentDeleted')),
      onError: (err) => toast.error(getActionErrorMessage(err, t('supplies.history.adjustmentDeleteAction'))),
    })
  }

  return (
    <div data-testid={`ledger-usage-${entry.id}`} className="flex items-center justify-between gap-3 p-3 bg-garage-bg border border-garage-border rounded-md">
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 text-sm">
          <span className="font-medium text-garage-text">{formatDateForDisplay(entry.ledger_date)}</span>
          <span className="text-xs px-1.5 py-0.5 rounded bg-warning/10 text-warning">
            {isJob ? t('supplies.history.job') : t('supplies.history.adjustment')}
          </span>
        </div>
        <div className="text-xs text-garage-text-muted mt-0.5">
          {formatSignedQuantity(entry.quantity, unit)}
          {' · '}
          {t('supplies.history.balance')}: {formatQuantity(entry.running_balance, unit)}
          {' · '}
          {formatCurrency(entry.cost)}
          {entry.cost_estimated && <Badge tone="muted" className="ml-1.5">{t('supplies.estimated')}</Badge>}
          {isJob && entry.service_visit_date && (
            <>
              {' · '}
              {t('supplies.history.serviceVisitDate')}: {formatDateForDisplay(entry.service_visit_date)}
            </>
          )}
        </div>
      </div>

      {isStandaloneAdjustment && (
        <button
          type="button"
          onClick={() => void handleDeleteAdjustment()}
          disabled={deleteAdjustment.isPending}
          className="p-1.5 text-garage-text-muted hover:text-danger rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex-shrink-0"
          aria-label={t('supplies.history.deleteAdjustment')}
          title={t('supplies.history.deleteAdjustment')}
        >
          <Trash2 className="w-4 h-4" />
        </button>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Log purchase / adjustment forms
// ---------------------------------------------------------------------------

/** The quantity field reads in the supply's unit, so a server bound should too. A count has none. */
function quantityUnits(unit: SupplyUnit): FieldUnits<'quantity'> | undefined {
  if (unit === 'count') return undefined
  return {
    quantity: {
      label: unitLabel(unit),
      precision: displayDecimals(unit),
      toDisplay: (canonical) => (canonical == null ? null : toDisplay(canonical, unit)),
    },
  }
}

/**
 * Neither inline form below has a zod resolver, so RHF's own `min` rule is
 * what normally enforces a positive quantity. But RHF's built-in min/max
 * check coerces the field value with unary `+` to compare it, which throws
 * a TypeError when the value is the `INVALID_NUMBER` symbol `registerDecimal`
 * emits for unparseable text (e.g. typing "abc"). A `validate` function
 * receives the raw value without that coercion, so it can reject the same
 * cases (empty, too small, and now also non-numeric) with the same message.
 *
 * A positive volume that converts below 1 mL gets its own message: the API
 * refuses anything under 1 mL (the smallest amount the ledger tracks, not a
 * storage limit), and "enter a quantity greater than 0" would be a lie.
 */
function validateSupplyQuantity(value: unknown, unit: SupplyUnit, t: TFunction): true | string {
  if (typeof value !== 'number' || Number.isNaN(value) || value <= 0) {
    return t('supplies.history.quantityRequired')
  }
  // 2.5 oil filters isn't a thing, and the API says so too.
  if (unit === 'count') {
    return Number.isInteger(value) ? true : t('supplies.history.quantityWholeNumber')
  }
  return toCanonical(value, unit) >= 0.001 ? true : t('supplies.history.quantityTooSmall')
}

/**
 * `total_cost` is optional (unlike quantity, which is required), so blank
 * passes. Anything typed, unparseable text (the INVALID_NUMBER sentinel)
 * included, gets the zod money fields' own check and messages: not a number,
 * negative, or past the API's cap. Native `min="0"` used to be the only guard
 * before this field left `type="number"`, and a negative total reached the API
 * as a generic banner instead of a field message.
 */
function validateCost(value: unknown, t: TFunction): true | string {
  return moneyError(t, value) ?? true
}

interface PurchaseFormValues {
  date: string
  quantity: number
  total_cost?: number
  supplier_id: string
  part_number: string
}

function PurchaseForm({
  supply,
  unit,
  onDone,
}: {
  supply: Supply
  unit: SupplyUnit
  onDone: () => void
}) {
  const { t } = useTranslation('common')
  const [error, setError] = useState<string | null>(null)
  const [file, setFile] = useState<File | null>(null)
  const [fileProblem, setFileProblem] = useState<string | null>(null)
  const publicSettings = usePublicSettings()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const addPurchase = useAddPurchase(supply.id)
  const uploadReceipt = useUploadReceipt(supply.id)
  const { data: addressBookEntries = [] } = useAddressBookEntries()
  const quantityUnit = unitLabel(unit)

  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
    setError: setFieldError,
  } = useForm<PurchaseFormValues>({
    defaultValues: {
      date: formatDateForInput(),
      quantity: undefined,
      total_cost: undefined,
      supplier_id: '',
      part_number: '',
    },
  })

  const supplierLabel = (entry: AddressBookEntry): string =>
    entry.business_name || entry.name || `#${entry.id}`

  const handleReceiptPick = (picked: File | undefined): void => {
    const problem = picked ? attachmentProblem(picked, t, uploadMaxBytes(publicSettings)) : null
    setFileProblem(problem)
    setFile(picked && !problem ? normalizedAttachment(picked) : null)
    // Emptied, so the box doesn't name a file that won't go up.
    if (problem && fileInputRef.current) fileInputRef.current.value = ''
  }

  const onSubmit = async (values: PurchaseFormValues) => {
    setError(null)
    try {
      const quantity = toCanonical(Number(values.quantity), unit)
      const totalCost =
        values.total_cost === undefined || Number.isNaN(values.total_cost) ? undefined : values.total_cost
      const purchase = await addPurchase.mutateAsync({
        date: values.date,
        quantity,
        total_cost: totalCost,
        supplier_id: values.supplier_id ? Number(values.supplier_id) : undefined,
        part_number: values.part_number?.trim() || undefined,
      })

      let receiptFailure: string | null = null
      if (file) {
        const formData = new FormData()
        formData.append('file', file)
        // The purchase is logged by now, so a receipt that fails is a toast.
        // Failing the form instead would have the next try log it twice.
        try {
          await uploadReceipt.mutateAsync({ purchaseId: purchase.id, formData })
        } catch (receiptError: unknown) {
          receiptFailure = getActionErrorMessage(receiptError, t('supplies.history.receiptUploadAction'))
        }
      }

      // One toast either way. A success toast after the error one covered it up.
      if (file && receiptFailure !== null) {
        toast.warning(t('supplies.history.receiptNotUploaded'), {
          description: t('supplies.history.receiptNotUploadedDetail', { name: file.name, reason: receiptFailure }),
        })
      } else {
        toast.success(t('supplies.history.purchaseLogged'))
      }
      reset({
        date: formatDateForInput(),
        quantity: undefined,
        total_cost: undefined,
        supplier_id: '',
        part_number: '',
      })
      setFile(null)
      if (fileInputRef.current) fileInputRef.current.value = ''
      onDone()
    } catch (err) {
      // attached.length === 0 catches a non-422 failure (network drop, 500):
      // it carries no field problems at all, so `unhandled` alone would stay
      // empty and this banner would never show.
      const { parsed, attached, unhandled } = applyServerErrors<PurchaseFormValues>(setFieldError, err, [
        'date',
        'quantity',
        'total_cost',
        'supplier_id',
        'part_number',
      ], quantityUnits(unit))
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('supplies.history.logPurchaseAction')))
      }
    }
  }

  return (
    <form
      onSubmit={(event) => void handleSubmit(onSubmit)(event)}
      className="border border-garage-border rounded-lg p-4 space-y-3 bg-garage-surface"
    >
      <h4 className="text-sm font-semibold text-garage-text">{t('supplies.history.logPurchase')}</h4>

      {error && (
        <div className="bg-danger/10 border border-danger rounded-lg p-2 text-sm text-danger">{error}</div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label htmlFor="purchase-date" className="block text-xs font-medium text-garage-text mb-1">
            {t('date')} <span className="text-danger">*</span>
          </label>
          <input
            type="date"
            id="purchase-date"
            {...register('date', { required: t('required') })}
            className="w-full px-3 py-2 border rounded-md focus:outline-none focus:ring-2 focus:ring-primary bg-garage-bg text-garage-text border-garage-border"
            disabled={isSubmitting}
          />
          <FormError error={errors.date} />
        </div>
        <div>
          <label htmlFor="purchase-quantity" className="block text-xs font-medium text-garage-text mb-1">
            {t('supplies.history.quantity')} {quantityUnit && `(${quantityUnit})`} <span className="text-danger">*</span>
          </label>
          <NumberInput
            id="purchase-quantity"
            {...registerDecimal(register, 'quantity', {
              required: t('supplies.history.quantityRequired'),
              validate: (val) => validateSupplyQuantity(val, unit, t),
            })}
            invalid={!!errors.quantity}
            disabled={isSubmitting}
          />
          <FormError error={errors.quantity} />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div>
          <label htmlFor="purchase-cost" className="block text-xs font-medium text-garage-text mb-1">
            {t('totalCost')}
          </label>
          <CurrencyInput
            id="purchase-cost"
            {...registerDecimal(register, 'total_cost', {
              validate: (val) => validateCost(val, t),
            })}
            invalid={!!errors.total_cost}
            disabled={isSubmitting}
          />
          <FormError error={errors.total_cost} />
        </div>
        <div>
          <label htmlFor="purchase-supplier" className="block text-xs font-medium text-garage-text mb-1">
            {t('supplies.history.supplier')}
          </label>
          <Select
            id="purchase-supplier"
            {...register('supplier_id')}
            disabled={isSubmitting}
            placeholder={t('supplies.history.noSupplier')}
            options={addressBookEntries.map((entry) => ({
              value: String(entry.id),
              label: supplierLabel(entry),
            }))}
          />
          <FormError error={errors.supplier_id} />
        </div>
      </div>

      <div>
        <label htmlFor="purchase-part-number" className="block text-xs font-medium text-garage-text mb-1">
          {t('supplies.partNumber')}
        </label>
        <div className="flex gap-2 items-start">
          <input
            type="text"
            id="purchase-part-number"
            {...register('part_number')}
            className="flex-1 px-3 py-2 border rounded-md focus:outline-none focus:ring-2 focus:ring-primary bg-garage-bg text-garage-text border-garage-border"
            disabled={isSubmitting}
          />
        </div>
        <FormError error={errors.part_number} />
      </div>

      <div>
        <label htmlFor="purchase-receipt" className="block text-xs font-medium text-garage-text mb-1">
          {t('supplies.history.receipt')}
        </label>
        <input
          ref={fileInputRef}
          type="file"
          id="purchase-receipt"
          accept={ATTACHMENT_ACCEPT}
          onChange={(e) => handleReceiptPick(e.target.files?.[0])}
          className="w-full text-sm text-garage-text"
          disabled={isSubmitting}
        />
        <p className="mt-1 text-xs text-garage-text-muted">{receiptFormats(t, uploadMaxMb(publicSettings))}</p>
        {fileProblem && (
          <p role="alert" className="mt-1 text-sm text-danger">
            {fileProblem}
          </p>
        )}
      </div>

      <div className="flex gap-2">
        <button
          type="submit"
          disabled={isSubmitting}
          className="px-4 py-2 text-sm btn btn-primary rounded-lg disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {isSubmitting ? t('saving') : t('save')}
        </button>
        <button
          type="button"
          onClick={onDone}
          disabled={isSubmitting}
          className="px-4 py-2 text-sm btn btn-secondary rounded-lg"
        >
          {t('cancel')}
        </button>
      </div>
    </form>
  )
}

interface AdjustmentFormValues {
  quantity: number
}

function AdjustmentForm({
  supply,
  unit,
  onDone,
}: {
  supply: Supply
  unit: SupplyUnit
  onDone: () => void
}) {
  const { t } = useTranslation('common')
  const [error, setError] = useState<string | null>(null)
  const addAdjustment = useAddAdjustment(supply.id)
  const quantityUnit = unitLabel(unit)

  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
    setError: setFieldError,
  } = useForm<AdjustmentFormValues>({ defaultValues: { quantity: undefined } })

  const onSubmit = async (values: AdjustmentFormValues) => {
    setError(null)
    try {
      const quantity = toCanonical(Number(values.quantity), unit)
      await addAdjustment.mutateAsync({ quantity })
      toast.success(t('supplies.history.adjustmentLogged'))
      reset({ quantity: undefined })
      onDone()
    } catch (err) {
      // attached.length === 0 catches a non-422 failure (network drop, 500):
      // it carries no field problems at all, so `unhandled` alone would stay
      // empty and this banner would never show.
      const { parsed, attached, unhandled } = applyServerErrors<AdjustmentFormValues>(setFieldError, err, ['quantity'], quantityUnits(unit))
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('supplies.history.logAdjustmentAction')))
      }
    }
  }

  return (
    <form
      onSubmit={handleSubmit(onSubmit)}
      className="border border-garage-border rounded-lg p-4 space-y-3 bg-garage-surface"
    >
      <h4 className="text-sm font-semibold text-garage-text">{t('supplies.history.logAdjustment')}</h4>
      <p className="text-xs text-garage-text-muted">{t('supplies.history.adjustmentHint')}</p>

      {error && (
        <div className="bg-danger/10 border border-danger rounded-lg p-2 text-sm text-danger">{error}</div>
      )}

      <div>
        <label htmlFor="adjustment-quantity" className="block text-xs font-medium text-garage-text mb-1">
          {t('supplies.history.quantity')} {quantityUnit && `(${quantityUnit})`} <span className="text-danger">*</span>
        </label>
        <NumberInput
          id="adjustment-quantity"
          {...registerDecimal(register, 'quantity', {
            required: t('supplies.history.quantityRequired'),
            validate: (val) => validateSupplyQuantity(val, unit, t),
          })}
          invalid={!!errors.quantity}
          disabled={isSubmitting}
        />
        <FormError error={errors.quantity} />
      </div>

      <div className="flex gap-2">
        <button
          type="submit"
          disabled={isSubmitting}
          className="px-4 py-2 text-sm btn btn-primary rounded-lg disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {isSubmitting ? t('saving') : t('save')}
        </button>
        <button
          type="button"
          onClick={onDone}
          disabled={isSubmitting}
          className="px-4 py-2 text-sm btn btn-secondary rounded-lg"
        >
          {t('cancel')}
        </button>
      </div>
    </form>
  )
}

// Pins its units for as long as it is open.
export default withUnitSession(SupplyHistoryModal)
