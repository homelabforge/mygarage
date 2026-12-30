import { useEffect, useState, useRef, type ChangeEvent, type ReactElement, type SyntheticEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Upload, FileText, DollarSign, Fuel, Edit2, Save, Palette, Shield, Leaf, Cog, Car } from 'lucide-react'
import api from '../services/api'
import { actionErrorMessage, isPdfBusy } from '../utils/httpErrorHandler'
import {
  applyControlledFieldErrors,
  withoutFieldError,
  type DisplayUnit,
  type FieldUnits,
} from '../utils/apiFormErrors'
import { parseDecimalInput, toPaddedInputText, toReadersNotation } from '../utils/decimalInput'
import { moneyTextError } from '../schemas/shared'
import { getActiveDecimalMark } from '@/constants/i18n'
import { Checkbox, Drawer, Input, NumberInput } from './ui'
import { useCurrencySymbol } from '../hooks/useCurrencySymbol'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'
import { useCurrencyDigits } from '../hooks/useCurrencyDigits'
import { formatStickerValue } from '../utils/formatUtils'
import { useUnitFormat } from '../hooks/useUnitFormat'
import { usePublicSettings } from '../hooks/queries/usePublicSettings'
import { isSettingOn } from '../utils/settingSwitch'
import { documentMaxBytes, documentMaxMb, megabytes } from '../utils/uploadLimits'
import { formatAtPrecision, seedUnitField, unitFieldUnchanged, type UnitFieldOrigin } from '../utils/unitFormat'
import { num } from '../utils/wireNumber'
import type { components } from '../types/api.generated'
import { withUnitSession } from '../contexts/UnitSession'

type StickerData = components['schemas']['WindowStickerResponse']

// OCR on a big scan is slow, and the server can still commit after we give
// up, so a timeout reads as maybe-uploaded and the reload on close may show it.
const UPLOAD_TIMEOUT_MS = 120_000
// WindowStickerService.STICKER_NOT_SAVED: the upload's 500 when it failed
// before its commit or rolled back, so nothing is on file and a retry is safe.
const STICKER_NOT_SAVED = 'sticker_not_saved'

function failedBeforeSaving(err: unknown): boolean {
  const detail = (err as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail
  return typeof detail === 'object' && detail !== null && (detail as { code?: unknown }).code === STICKER_NOT_SAVED
}

// The review save is one small write, so 30 s is plenty. Past that the drawer
// lets go, and close reloads since the upload is already on file.
const SAVE_TIMEOUT_MS = 30_000

// Widths match the vehicle columns, so an overlong value stops at the input
// instead of coming back as a 422.
const TEXT_FIELDS = {
  exterior_color: 100,
  interior_color: 100,
  sticker_engine_description: 150,
  sticker_transmission_description: 150,
  sticker_drivetrain: 50,
  wheel_specs: 100,
  tire_specs: 100,
  warranty_powertrain: 100,
  warranty_basic: 100,
  environmental_rating_ghg: 10,
  environmental_rating_smog: 10,
  assembly_location: 100,
} as const
type TextField = keyof typeof TEXT_FIELDS
const TEXT_KEYS = Object.keys(TEXT_FIELDS) as TextField[]

const MONEY_FIELDS = ['msrp_base', 'msrp_options', 'destination_charge', 'msrp_total'] as const
type MoneyField = (typeof MONEY_FIELDS)[number]

// Stored in L/100 km, shown and edited in the user's unit.
const ECONOMY_FIELDS = [
  'fuel_economy_city_l_per_100km',
  'fuel_economy_highway_l_per_100km',
  'fuel_economy_combined_l_per_100km',
] as const
type EconomyField = (typeof ECONOMY_FIELDS)[number]

type ReviewField = TextField | MoneyField | EconomyField

// Every editable field renders its own fieldErrors alert, so a 422 on any of
// them lands inline. A key listed here without an alert would swallow its
// error: it counts as attached, which suppresses the banner.
const WINDOW_STICKER_KNOWN_FIELDS: readonly ReviewField[] = [...MONEY_FIELDS, ...ECONOMY_FIELDS, ...TEXT_KEYS]

/** The economy fields show the user's consumption unit, so a server bound on one reads in it. */
const economyUnits = (unit: DisplayUnit): FieldUnits<EconomyField> =>
  Object.fromEntries(ECONOMY_FIELDS.map((key) => [key, unit]))

interface WindowStickerUploadProps {
  vin: string
  /** A sticker is already on file, so the upload asks whether to keep its values. */
  hasExistingSticker?: boolean
  /** The review was saved. The caller closes the drawer and reloads. */
  onSuccess: () => void
  /** Closed without saving the review. `uploaded`: the server already holds a
   *  sticker from this drawer, since the upload commits before the review. */
  onClose: (uploaded: boolean) => void
}

function WindowStickerUpload({
  vin,
  hasExistingSticker = false,
  onSuccess,
  onClose,
}: WindowStickerUploadProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const currencySymbol = useCurrencySymbol()
  const { currencyCode, locale } = useCurrencyPreference()
  const moneyDigits = useCurrencyDigits()
  const u = useUnitFormat()
  // Both read as on until /settings/public says otherwise (the backend's
  // default); a failed read hides nothing, and the upload's 409 still stops it.
  const publicSettings = usePublicSettings()
  const stickerMaxMb = documentMaxMb(publicSettings)
  const stickersOn = isSettingOn(publicSettings.window_sticker_enabled, true)
  const ocrOn = isSettingOn(publicSettings.window_sticker_ocr_enabled, true)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [success, setSuccess] = useState<string | null>(null)
  // Its own tone: the upload worked, but the scan gave the review nothing.
  const [notice, setNotice] = useState<string | null>(null)
  // On by default (D1): a re-scan only fills what's empty.
  const [keepSaved, setKeepSaved] = useState(true)
  const [file, setFile] = useState<File | null>(null)
  // What the upload stored, and the review's edits as typed. Save sends only
  // the fields whose value differs from the seed, so an untouched review
  // writes nothing back.
  const [seed, setSeed] = useState<StickerData | null>(null)
  const [draft, setDraft] = useState<Record<ReviewField, string> | null>(null)
  const [economyOrigins, setEconomyOrigins] = useState<Record<EconomyField, UnitFieldOrigin> | null>(null)
  const [editMode, setEditMode] = useState(false)
  const [dragActive, setDragActive] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)
  // The second between a saved review and the reload. One timer at a time,
  // so a save only ever reloads the page once.
  const finishTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [finishing, setFinishing] = useState(false)
  // A save that lands after the drawer is gone reloads nothing, and once the
  // reload has fired a late Escape can't ask for a second one.
  const mounted = useRef(true)
  const reloaded = useRef(false)
  // The upload failed with no answer or a 5xx that doesn't say it saved
  // nothing. The service commits before the route answers, so the sticker may
  // be on file anyway, and a retry could race that late commit. So no retry:
  // close reloads and shows what's there.
  const [maybeUploaded, setMaybeUploaded] = useState(false)

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      if (finishTimer.current !== null) clearTimeout(finishTimer.current)
    }
  }, [])

  const reload = (): void => {
    reloaded.current = true
    onSuccess()
  }

  // The upload commits before the review, so a cancelled review still left a
  // new sticker on the vehicle, and the page has to know to reload.
  const close = (): void => {
    if (reloaded.current) return
    // The upload or the save is still out and either can commit, so stay open
    // until it answers. A failed answer frees this again.
    if (uploading) return
    // The save landed, so reload now instead of waiting out the second.
    if (finishTimer.current !== null) {
      clearTimeout(finishTimer.current)
      finishTimer.current = null
      reload()
      return
    }
    onClose(seed !== null || maybeUploaded)
  }

  const handleDrag = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    if (e.type === 'dragenter' || e.type === 'dragover') {
      setDragActive(true)
    } else if (e.type === 'dragleave') {
      setDragActive(false)
    }
  }

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setDragActive(false)

    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleFile(e.dataTransfer.files[0])
    }
  }

  const handleFileInput = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files[0]) {
      handleFile(e.target.files[0])
    }
  }

  const handleFile = (selectedFile: File) => {
    // Validate file type
    const validTypes = ['application/pdf', 'image/jpeg', 'image/jpg', 'image/png']
    if (!validTypes.includes(selectedFile.type)) {
      setError(t('windowSticker.misc.invalidFileType'))
      return
    }

    // The server's documents limit; unknown means the server checks alone.
    const maxBytes = documentMaxBytes(publicSettings)
    if (maxBytes !== null && selectedFile.size > maxBytes) {
      setError(t('windowSticker.misc.fileTooLargeLimit', { size: megabytes(maxBytes) }))
      return
    }

    setFile(selectedFile)
    setError(null)
  }

  const handleSubmit = async (e: SyntheticEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (!file) return

    setUploading(true)
    setError(null)
    setFieldErrors({})
    setSuccess(null)
    setNotice(null)

    try {
      const formData = new FormData()
      formData.append('file', file)
      if (hasExistingSticker && !keepSaved) formData.append('replace', 'true')

      const response = await api.post(`/vehicles/${vin}/window-sticker/upload`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: UPLOAD_TIMEOUT_MS,
      })

      const data = response.data as StickerData
      const origins = Object.fromEntries(
        ECONOMY_FIELDS.map((key) => [key, seedUnitField(num(data[key]), u.consumption)])
      ) as Record<EconomyField, UnitFieldOrigin>
      const seeded = {} as Record<ReviewField, string>
      for (const key of TEXT_KEYS) seeded[key] = data[key] ?? ''
      // Numbers show the reader's way, money at the currency's digits; the diff
      // below compares them as amounts.
      for (const key of MONEY_FIELDS) {
        const amount = num(data[key])
        seeded[key] =
          amount !== null && Number.isFinite(amount)
            ? toPaddedInputText(amount, moneyDigits)
            : toReadersNotation(String(data[key] ?? ''))
      }
      for (const key of ECONOMY_FIELDS) seeded[key] = toReadersNotation(origins[key].display)
      setSeed(data)
      setEconomyOrigins(origins)
      setDraft(seeded)
      // OCR off: stored unscanned. Same review as a scan that read nothing.
      if (data.ocr_skipped) setNotice(t('windowSticker.ocrSkipped'))
      else if (data.scan_read_nothing) setNotice(t('windowSticker.scanReadNothing'))
      else setSuccess(t('windowSticker.misc.uploadSuccess'))
      setEditMode(true)
    } catch (err) {
      const { parsed, attached, unhandled, errorsByField } = applyControlledFieldErrors(
        err,
        WINDOW_STICKER_KNOWN_FIELDS,
        economyUnits(u.consumption)
      )
      // A busy reader rolled the upload back, so the sticker on file stands and a retry is safe.
      if (isPdfBusy(err)) {
        setError(t('windowSticker.misc.readerBusy'))
        return
      }
      if (parsed.isNetworkError || (parsed.status >= 500 && !failedBeforeSaving(err))) {
        setMaybeUploaded(true)
        setError(t('windowSticker.misc.uploadUnconfirmed'))
        return
      }
      if (attached.length > 0) {
        setFieldErrors(errorsByField)
      }
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('windowSticker.uploadAction')))
      }
    } finally {
      setUploading(false)
    }
  }

  // The fields that differ from what the upload stored, plus any text that
  // doesn't parse as a number.
  const collectChanges = (
    stored: StickerData,
    typed: Record<ReviewField, string>,
    origins: Record<EconomyField, UnitFieldOrigin>
  ): { changes: Record<string, string | number | null>; problems: Record<string, string> } => {
    const changes: Record<string, string | number | null> = {}
    const problems: Record<string, string> = {}
    const invalid = t('common:validation.amount.invalid')

    for (const key of TEXT_KEYS) {
      if (typed[key] === (stored[key] ?? '')) continue
      changes[key] = typed[key] === '' ? null : typed[key]
    }
    for (const key of MONEY_FIELDS) {
      // As an amount, so the seed shown the comma way is still the seed.
      if (unitFieldUnchanged(typed[key], { canonical: null, display: String(stored[key] ?? '') })) continue
      // Unreadable, negative or past the API's MONEY_MAX, said on the field.
      const problem = moneyTextError(t, typed[key])
      if (problem) {
        problems[key] = problem
        continue
      }
      const parsed = parseDecimalInput(typed[key], getActiveDecimalMark())
      const value = parsed.kind === 'value' ? parsed.value : null
      if (value !== num(stored[key])) changes[key] = value
    }
    for (const key of ECONOMY_FIELDS) {
      // Compared as a quantity: 7.84 L/100 km shows as 30.0 mpg, and 30.0 mpg
      // converted back would not be 7.84.
      if (unitFieldUnchanged(typed[key], origins[key])) continue
      const parsed = parseDecimalInput(typed[key], getActiveDecimalMark())
      if (parsed.kind === 'invalid') {
        problems[key] = invalid
        continue
      }
      changes[key] = parsed.kind === 'empty' ? null : u.consumption.toCanonical(parsed.value)
    }
    return { changes, problems }
  }

  const finish = () => {
    if (!mounted.current) return
    setNotice(null)
    setSuccess(t('windowSticker.misc.saveSuccess'))
    setFinishing(true)
    if (finishTimer.current !== null) clearTimeout(finishTimer.current)
    finishTimer.current = setTimeout(() => {
      finishTimer.current = null
      reload()
    }, 1000)
  }

  const handleSaveEdits = async () => {
    if (!seed || !draft || !economyOrigins) return

    setError(null)
    setFieldErrors({})

    const { changes, problems } = collectChanges(seed, draft, economyOrigins)
    if (Object.keys(problems).length > 0) {
      setFieldErrors(problems)
      return
    }
    // The upload already stored everything, so an untouched review is done.
    if (Object.keys(changes).length === 0) {
      finish()
      return
    }

    setUploading(true)
    try {
      await api.patch(`/vehicles/${vin}/window-sticker/data`, changes, { timeout: SAVE_TIMEOUT_MS })
      finish()
    } catch (err) {
      const { parsed, attached, unhandled, errorsByField } = applyControlledFieldErrors(
        err,
        WINDOW_STICKER_KNOWN_FIELDS,
        economyUnits(u.consumption)
      )
      if (attached.length > 0) {
        setFieldErrors(errorsByField)
      }
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('windowSticker.saveAction')))
      }
    } finally {
      setUploading(false)
    }
  }

  // What a review box takes either way. Numbers get NumberInput, for its "Read as" hint.
  const reviewBoxProps = (key: ReviewField, placeholder?: string) => ({
    value: draft?.[key] ?? '',
    onChange: (e: ChangeEvent<HTMLInputElement>) => {
      const value = e.target.value
      setDraft((prev) => (prev ? { ...prev, [key]: value } : prev))
      setFieldErrors((prev) => withoutFieldError(prev, key))
    },
    disabled: !editMode,
    placeholder,
    invalid: !!fieldErrors[key],
    'aria-describedby': fieldErrors[key] ? `sticker-${key}-error` : undefined,
  })

  const reviewInput = (key: ReviewField, label: string, placeholder?: string, unit?: string) => (
    <div>
      <label htmlFor={`sticker-${key}`} className="block text-xs text-garage-text-muted mb-1">
        {label}
        {unit ? ` (${unit})` : ''}
      </label>
      {key in TEXT_FIELDS ? (
        <Input id={`sticker-${key}`} maxLength={TEXT_FIELDS[key as TextField]} {...reviewBoxProps(key, placeholder)} />
      ) : (
        <NumberInput id={`sticker-${key}`} {...reviewBoxProps(key, placeholder)} />
      )}
      {fieldErrors[key] && (
        <p id={`sticker-${key}-error`} role="alert" className="mt-1 text-xs text-danger-500">{fieldErrors[key]}</p>
      )}
    </div>
  )

  const optionsDetail = seed?.window_sticker_options_detail ?? {}
  const standardItems = Array.isArray(seed?.standard_equipment?.items)
    ? (seed.standard_equipment.items as unknown[]).map(String)
    : []

  return (
    <Drawer
      open
      onClose={close}
      title={t('windowSticker.uploadTitle')}
      icon={FileText}
      width="xl"
      nested
      closeLabel={t('common:close')}
    >
      <form onSubmit={handleSubmit} className="space-y-6">
        {error && (
          <div role="alert" className="bg-danger-500/10 border border-danger-500 rounded-lg p-3">
            <p className="text-sm text-danger-500">{error}</p>
          </div>
        )}

        {/* One banner for both: whatever sets one clears the other. Always
            mounted, so its text lands in a live region that's already there,
            and sr-only while empty so it takes no room (it's never the last child). */}
        <div
          role="status"
          className={
            success
              ? 'bg-success-500/10 border border-success-500 rounded-lg p-3'
              : notice
                ? 'bg-warning-500/10 border border-warning-500 rounded-lg p-3'
                : 'sr-only'
          }
        >
          {success ? (
            <p className="text-sm text-success-500">{success}</p>
          ) : notice ? (
            <p className="text-sm text-warning-500">{notice}</p>
          ) : null}
        </div>

        {!seed && !stickersOn && (
          <>
            <div className="bg-warning-500/10 border border-warning-500 rounded-lg p-3">
              <p className="text-sm text-warning-500">{t('windowSticker.stickersSwitchedOff')}</p>
            </div>
            <div className="flex justify-end">
              <button
                type="button"
                onClick={close}
                className="px-4 py-2 bg-garage-bg border border-garage-border text-garage-text rounded-lg hover:bg-garage-border/50 transition-colors"
              >
                {t('windowSticker.misc.cancel')}
              </button>
            </div>
          </>
        )}

        {!seed && stickersOn && maybeUploaded && (
          <div className="flex justify-end">
            <button
              type="button"
              onClick={close}
              className="px-4 py-2 bg-garage-bg border border-garage-border text-garage-text rounded-lg hover:bg-garage-border/50 transition-colors"
            >
              {t('common:close')}
            </button>
          </div>
        )}

        {!seed && stickersOn && !maybeUploaded && (
          <>
            {!ocrOn && (
              <div className="bg-warning-500/10 border border-warning-500 rounded-lg p-3">
                <p className="text-sm text-warning-500">{t('windowSticker.ocrSwitchedOff')}</p>
              </div>
            )}

            {/* Unscanned, the upload neither fills nor clears a field, so
                there is nothing for "keep" to choose between. */}
            {hasExistingSticker && ocrOn && (
              <div className="space-y-1">
                <Checkbox
                  label={t('windowSticker.keepSavedValues')}
                  checked={keepSaved}
                  onChange={(e) => setKeepSaved(e.target.checked)}
                  disabled={uploading}
                />
                <p className="text-xs text-text-mute">{t('windowSticker.keepSavedValuesHint')}</p>
              </div>
            )}

            <div
              className={`border-2 border-dashed rounded-lg p-12 text-center transition-colors ${
                dragActive
                  ? 'border-primary bg-primary/10'
                  : 'border-garage-border hover:border-primary/50'
              }`}
              onDragEnter={handleDrag}
              onDragLeave={handleDrag}
              onDragOver={handleDrag}
              onDrop={handleDrop}
            >
              <FileText className="w-12 h-12 text-garage-text-muted mx-auto mb-4" />
              <p className="text-garage-text mb-2">
                {t('windowSticker.misc.dragDropPrompt')}
              </p>
              <p className="text-sm text-garage-text-muted mb-4">
                {stickerMaxMb === null
                  ? t('windowSticker.fileTypesNoSize')
                  : t('windowSticker.fileTypes', { size: stickerMaxMb })}
              </p>
              <input
                ref={fileInputRef}
                type="file"
                accept="application/pdf,image/jpeg,image/jpg,image/png"
                onChange={handleFileInput}
                className="hidden"
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors"
              >
                {t('windowSticker.misc.selectFile')}
              </button>
            </div>

            {file && (
              <div className="bg-garage-bg rounded-lg p-4 border border-garage-border">
                <div className="flex items-center gap-3">
                  <FileText className="w-8 h-8 text-(--accent-fg)" />
                  <div className="flex-1">
                    <p className="text-sm font-medium text-garage-text">{file.name}</p>
                    <p className="text-xs text-garage-text-muted">
                      {formatAtPrecision(file.size / 1024 / 1024, 2)} MB
                    </p>
                  </div>
                </div>
              </div>
            )}

            <div className="flex justify-end gap-3">
              <button
                type="button"
                onClick={close}
                disabled={uploading}
                className="px-4 py-2 bg-garage-bg border border-garage-border text-garage-text rounded-lg hover:bg-garage-border/50 transition-colors disabled:opacity-50"
              >
                {t('windowSticker.misc.cancel')}
              </button>
              <button
                type="submit"
                disabled={!file || uploading}
                className="flex items-center gap-2 px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <Upload className="w-4 h-4" />
                {uploading
                  ? t('windowSticker.uploading')
                  : ocrOn
                    ? t('windowSticker.uploadAndExtract')
                    : t('windowSticker.upload')}
              </button>
            </div>
          </>
        )}

        {seed && (
          <>
            <div className="bg-garage-bg rounded-lg p-4 border border-garage-border max-h-[60vh] overflow-y-auto">
              <div className="flex items-center justify-between mb-4 sticky top-0 bg-garage-bg pb-2">
                <div>
                  <h3 className="text-lg font-semibold text-garage-text">{t('windowSticker.extractedData')}</h3>
                  {seed.window_sticker_parser_used && (
                    <p className="text-xs text-garage-text-muted">
                      {t('detail.misc.parser', { parser: seed.window_sticker_parser_used })}
                      {seed.window_sticker_confidence_score && (
                        <span className="ml-2">
                          {t('windowSticker.misc.confidence', {
                            percent: Math.round(Number(seed.window_sticker_confidence_score)),
                          })}
                        </span>
                      )}
                    </p>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => setEditMode(!editMode)}
                  className="flex items-center gap-2 px-3 py-1 text-sm bg-garage-surface border border-garage-border text-garage-text rounded hover:bg-garage-border/50 transition-colors"
                >
                  <Edit2 className="w-4 h-4" />
                  {editMode ? t('windowSticker.viewMode') : t('windowSticker.editMode')}
                </button>
              </div>

              <div className="space-y-6">
                {/* MSRP Section */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-garage-text font-medium">
                    <DollarSign className="w-5 h-5 text-(--accent-fg)" />
                    <span>{t('windowSticker.msrpPricing')}</span>
                  </div>
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-3 ml-7">
                    {/* No grouping in the placeholders: a comma is the decimal point in most of our locales. */}
                    {reviewInput('msrp_base', t('detail.misc.basePrice'), '91860', currencySymbol)}
                    {reviewInput('msrp_options', t('detail.misc.options'), '11055', currencySymbol)}
                    {reviewInput('destination_charge', t('detail.misc.destination'), '2095', currencySymbol)}
                    {reviewInput('msrp_total', t('detail.misc.totalMsrp'), '102915', currencySymbol)}
                  </div>
                </div>

                {/* Colors Section */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-garage-text font-medium">
                    <Palette className="w-5 h-5 text-(--accent-fg)" />
                    <span>{t('windowSticker.misc.colors')}</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3 ml-7">
                    {reviewInput('exterior_color', t('detail.misc.exteriorColor'), t('windowSticker.misc.exteriorColorPlaceholder'))}
                    {reviewInput('interior_color', t('detail.misc.interiorColor'), t('windowSticker.misc.interiorColorPlaceholder'))}
                  </div>
                </div>

                {/* Vehicle Specs Section */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-garage-text font-medium">
                    <Cog className="w-5 h-5 text-(--accent-fg)" />
                    <span>{t('windowSticker.misc.vehicleSpecs')}</span>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3 ml-7">
                    {reviewInput('sticker_engine_description', t('detail.misc.engine'), t('windowSticker.misc.enginePlaceholder'))}
                    {reviewInput('sticker_transmission_description', t('detail.misc.transmission'), t('windowSticker.misc.transmissionPlaceholder'))}
                    {reviewInput('sticker_drivetrain', t('detail.misc.drivetrain'), t('wizard.misc.driveTypePlaceholder'))}
                    {reviewInput('wheel_specs', t('detail.misc.wheels'), t('windowSticker.misc.wheelsPlaceholder'))}
                    {reviewInput('tire_specs', t('detail.misc.tires'), 'LT285/60R20E')}
                  </div>
                </div>

                {/* Fuel Economy Section: always shown, so you can add what the OCR missed. */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-garage-text font-medium">
                    <Fuel className="w-5 h-5 text-(--accent-fg)" />
                    <span>{t('windowSticker.misc.fuelEconomyUnit', { unit: u.consumption.label })}</span>
                  </div>
                  <div className="grid grid-cols-3 gap-3 ml-7">
                    {reviewInput('fuel_economy_city_l_per_100km', t('detail.misc.city'))}
                    {reviewInput('fuel_economy_highway_l_per_100km', t('detail.misc.highway'))}
                    {reviewInput('fuel_economy_combined_l_per_100km', t('detail.misc.combined'))}
                  </div>
                </div>

                {/* Warranty Section */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-garage-text font-medium">
                    <Shield className="w-5 h-5 text-(--accent-fg)" />
                    <span>{t('detail.warranty')}</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3 ml-7">
                    {reviewInput('warranty_powertrain', t('detail.powertrain'), t('windowSticker.misc.warrantyPowertrainPlaceholder'))}
                    {reviewInput('warranty_basic', t('detail.misc.basic'), t('windowSticker.misc.warrantyBasicPlaceholder'))}
                  </div>
                </div>

                {/* Environmental Ratings Section: always shown, same as fuel economy. */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-garage-text font-medium">
                    <Leaf className="w-5 h-5 text-(--accent-fg)" />
                    <span>{t('windowSticker.misc.environmentalRatings')}</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3 ml-7">
                    {reviewInput('environmental_rating_ghg', t('windowSticker.misc.greenhouseGas'), 'A+')}
                    {reviewInput('environmental_rating_smog', t('detail.misc.smogRating'), 'A+')}
                  </div>
                </div>

                {/* Assembly Location */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-garage-text font-medium">
                    <Car className="w-5 h-5 text-(--accent-fg)" />
                    <span>{t('windowSticker.misc.assemblyAndVin')}</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3 ml-7">
                    {reviewInput('assembly_location', t('detail.misc.assemblyLocation'), t('windowSticker.misc.assemblyLocationPlaceholder'))}
                    {seed.window_sticker_extracted_vin && (
                      <div>
                        <label className="block text-xs text-garage-text-muted mb-1">{t('windowSticker.misc.extractedVin')}</label>
                        <input
                          type="text"
                          value={seed.window_sticker_extracted_vin}
                          disabled={true}
                          className="w-full px-3 py-2 bg-garage-surface border border-garage-border rounded text-garage-text text-sm disabled:opacity-60 font-mono"
                        />
                      </div>
                    )}
                  </div>
                </div>

                {/* Options Detail (if available) */}
                {Object.keys(optionsDetail).length > 0 && (
                  <div className="space-y-3">
                    <div className="flex items-center gap-2 text-garage-text font-medium">
                      <DollarSign className="w-5 h-5 text-(--accent-fg)" />
                      <span>{t('windowSticker.misc.optionsDetail')}</span>
                    </div>
                    <div className="ml-7 bg-garage-surface rounded p-3 border border-garage-border">
                      <div className="space-y-1 text-sm">
                        {Object.entries(optionsDetail).map(([name, price]) => {
                          // Prices come back as strings and some read "Included", which
                          // stays a word instead of getting a currency sign glued on.
                          const value = formatStickerValue(price, { currencyCode, locale })
                          return (
                            <div key={name} className="flex justify-between">
                              <span className="text-garage-text-muted">{name}</span>
                              {value && <span className="text-garage-text">{value}</span>}
                            </div>
                          )
                        })}
                      </div>
                    </div>
                  </div>
                )}

                {/* Standard Equipment (if available) */}
                {standardItems.length > 0 && (
                  <div className="space-y-3">
                    <div className="flex items-center gap-2 text-garage-text font-medium">
                      <FileText className="w-5 h-5 text-(--accent-fg)" />
                      <span>
                        {t('windowSticker.misc.standardEquipmentCount', {
                          count: standardItems.length,
                        })}
                      </span>
                    </div>
                    <div className="ml-7 bg-garage-surface rounded p-3 border border-garage-border max-h-40 overflow-y-auto">
                      <ul className="text-sm text-garage-text-muted space-y-1">
                        {standardItems.slice(0, 20).map((item, i) => (
                          <li key={i} className="truncate">{item}</li>
                        ))}
                        {standardItems.length > 20 && (
                          <li className="text-(--accent-fg)">
                            {t('windowSticker.misc.andMore', {
                              count: standardItems.length - 20,
                            })}
                          </li>
                        )}
                      </ul>
                    </div>
                  </div>
                )}
              </div>
            </div>

            <div className="flex justify-end gap-3">
              <button
                type="button"
                onClick={close}
                disabled={uploading}
                className="px-4 py-2 bg-garage-bg border border-garage-border text-garage-text rounded-lg hover:bg-garage-border/50 transition-colors disabled:opacity-50"
              >
                {t('windowSticker.misc.cancel')}
              </button>
              <button
                type="button"
                onClick={handleSaveEdits}
                disabled={uploading || finishing}
                className="flex items-center gap-2 px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors disabled:opacity-50"
              >
                <Save className="w-4 h-4" />
                {uploading ? t('windowSticker.misc.saving') : t('windowSticker.misc.saveData')}
              </button>
            </div>
          </>
        )}
      </form>
    </Drawer>
  )
}

// Pins its units for as long as it is open (R4).
export default withUnitSession(WindowStickerUpload)
