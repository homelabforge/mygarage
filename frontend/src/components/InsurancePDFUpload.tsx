import { useState, useRef, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import api from '../services/api'
import { getActionErrorMessage, isPhotoTooLarge, isReadTimedOut, statusDetail } from '../utils/httpErrorHandler'
import {
  consentParams,
  isAiNotConfigured,
  visionConsentAsk,
  type FileConsentAsk,
} from '../services/registrationCertificateService'
import type { InsurancePDFParseResponse } from '../types/insurance'
import { CloudUpload, AlertTriangle, CheckCircle } from 'lucide-react'
import { Button, Card, Chip, Dialog } from './ui'
import type { Tone } from './ui'
import VisionConsentPrompt from './VisionConsentPrompt'
import { vinForDisplay } from '../utils/vehicleIdentifier'

// LD3: confidence is off-accent (§4.3); high→success, medium→warning, low→danger.
// `rejected` is the vision model's value the validators refused (#211).
const CONFIDENCE_TONE: Record<'high' | 'medium' | 'low' | 'rejected', Tone> = {
  high: 'success',
  medium: 'warning',
  low: 'danger',
  rejected: 'danger',
}

/** A PDF with a text layer is read on the server. A photo goes to the vision
 *  model with AI document reading on, else to Tesseract, so it's always welcome. */
const ANY_ACCEPT = '.pdf,application/pdf,image/jpeg,image/png,image/heic,image/heif,.jpg,.jpeg,.png,.heic,.heif'
const IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/heic', 'image/heif']
const IMAGE_EXTENSIONS = /\.(jpe?g|png|heic|heif)$/i

const isPdfFile = (file: File) =>
  file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf')
const isImageFile = (file: File) => IMAGE_TYPES.includes(file.type) || IMAGE_EXTENSIONS.test(file.name)
const acceptable = (file: File): boolean => isPdfFile(file) || isImageFile(file)

/** The 422 detail the parse answers with when Tesseract got nothing out of a photo. */
const PHOTO_UNREADABLE = 'photo_unreadable'

const isPhotoUnreadable = (error: unknown): boolean => statusDetail(error, 422) === PHOTO_UNREADABLE

/**
 * Parsed-policy field name -> translation key.
 *
 * Domain verified against the `data` block built by parse_insurance_pdf in
 * backend/app/routes/insurance.py (provider, policy_number, policy_type,
 * start_date, end_date, premium_amount, premium_frequency, deductible,
 * notes), which matches InsurancePDFParseResponse. The standard coverages are
 * NOT here: they are per vehicle, and the form shows them in its own
 * checklist rather than as a parsed policy-level field. Keys are
 * explicit literals, never built by interpolation, so
 * scripts/validate-i18n-usage.ts can resolve them statically. A field the
 * backend adds later falls through to humanizeFieldName below so it still
 * renders something readable.
 */
const INSURANCE_FIELD_KEYS: Record<string, string> = {
  provider: 'insuranceFields.provider',
  policy_number: 'insuranceFields.policyNumber',
  policy_type: 'insuranceFields.policyType',
  start_date: 'insuranceFields.startDate',
  end_date: 'insuranceFields.endDate',
  premium_amount: 'insuranceFields.premiumAmount',
  premium_frequency: 'insuranceFields.premiumFrequency',
  deductible: 'insuranceFields.deductible',
  no_claims_class: 'insuranceFields.noClaimsClass',
  notes: 'insuranceFields.notes',
}

/** Last-resort label for an unmapped backend field: "policy_number" -> "Policy Number". */
function humanizeFieldName(key: string): string {
  return key.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase())
}

/** Every parser reports the two dates under ONE confidence key, `dates`. */
const CONFIDENCE_ALIAS: Record<string, string> = { start_date: 'dates', end_date: 'dates' }

interface InsurancePDFUploadProps {
  /** The whole parse: the policy-level data AND every vehicle on the document. */
  onDataExtracted: (parsed: InsurancePDFParseResponse) => void
  onClose: () => void
}

export default function InsurancePDFUpload({ onDataExtracted, onClose }: InsurancePDFUploadProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const [file, setFile] = useState<File | null>(null)
  const [uploading, setUploading] = useState(false)
  const [parseResult, setParseResult] = useState<InsurancePDFParseResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [dragActive, setDragActive] = useState(false)
  // Set while the server waits for a yes before sending a scan to this host,
  // with the file it asked about: a yes only ever sends that one.
  const [consent, setConsent] = useState<FileConsentAsk | null>(null)
  // The file picked right now, for a request that answers after the pick changed.
  const selectedRef = useRef<File | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const invalidTypeMessage = t('insurancePdfUpload.errorInvalidTypeAny')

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
      const droppedFile = e.dataTransfer.files[0]
      if (acceptable(droppedFile)) {
        select(droppedFile)
      } else {
        setError(invalidTypeMessage)
      }
    }
  }

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files[0]) {
      const selectedFile = e.target.files[0]
      if (acceptable(selectedFile)) {
        select(selectedFile)
      } else {
        setError(invalidTypeMessage)
      }
    }
  }

  // A new pick drops any consent asked about the old one.
  const select = (picked: File): void => {
    selectedRef.current = picked
    setFile(picked)
    setError(null)
    setConsent(null)
  }

  const handleUpload = async (consented: { file: File; endpoint: string } | null = null) => {
    // With consent, only the file it was asked for, and only while it's still the pick.
    const submitted = consented?.file ?? file
    if (!submitted || (consented !== null && consented.file !== selectedRef.current)) return

    setUploading(true)
    setError(null)
    setParseResult(null)
    setConsent(null)

    try {
      const formData = new FormData()
      formData.append('file', submitted)

      const response = await api.post('/insurance/parse-pdf', formData, {
        headers: {
          'Content-Type': 'multipart/form-data',
        },
        // Only after the person said yes to the endpoint the server named.
        ...(consented ? { params: consentParams(consented.endpoint) } : {}),
      })

      // An answer about a file that's no longer picked never fills the form.
      if (submitted !== selectedRef.current) return
      setParseResult(response.data)
    } catch (err) {
      // Same for a failure, consent included: the new pick parses on its own.
      if (submitted !== selectedRef.current) return
      const asked = visionConsentAsk(err)
      if (asked !== null) {
        setConsent({ ...asked, file: submitted })
      } else if (isPhotoUnreadable(err)) {
        setError(t('insurancePdfUpload.photoUnreadable'))
      } else if (isPhotoTooLarge(err)) {
        setError(t('insurancePdfUpload.photoTooLarge'))
      } else if (isReadTimedOut(err)) {
        setError(t('common:errors.readTimedOut'))
      } else if (isAiNotConfigured(err)) {
        // Only a scanned PDF gets here now: a photo is read offline or is unreadable.
        setError(t('insurancePdfUpload.scanNeedsAi'))
      } else {
        setError(getActionErrorMessage(err, t('insurancePdfUpload.parseAction')))
      }
    } finally {
      setUploading(false)
    }
  }

  const handleUseData = () => {
    if (!parseResult) return
    onDataExtracted(parseResult)
    onClose()
  }

  // A result only lands for the file still picked, so that's the one it read.
  const readPhoto = file !== null && !isPdfFile(file)

  const getConfidenceBadge = (field: string) => {
    const confidence = parseResult?.confidence[CONFIDENCE_ALIAS[field] ?? field]
    if (!confidence) return null

    const labels = {
      high: t('insurancePdfUpload.confidenceHigh'),
      medium: t('insurancePdfUpload.confidenceMedium'),
      low: t('insurancePdfUpload.confidenceLow'),
      rejected: t('insurancePdfUpload.confidenceRejected'),
    }

    return <Chip tone={CONFIDENCE_TONE[confidence]}>{labels[confidence]}</Chip>
  }

  // Not while a parse is out: its answer would land in a closed dialog.
  const close = (): void => {
    if (!uploading) onClose()
  }

  // A Dialog sits above the policy drawer it opens from, so it stays live over it.
  return (
    <Dialog
      open
      onClose={close}
      title={t('insurancePdfUpload.title')}
      closeLabel={t('common:close')}
      size="2xl"
    >
      {!parseResult ? (
        <>
          {/* Upload Area (G4b dropzone) */}
          <div
            className={`border-2 border-dashed rounded-lg p-8 text-center ${
              dragActive ? 'border-(--accent-line) bg-(--accent-soft)' : 'border-border'
            }`}
            onDragEnter={handleDrag}
            onDragLeave={handleDrag}
            onDragOver={handleDrag}
            onDrop={handleDrop}
          >
            <CloudUpload aria-hidden="true" className="w-12 h-12 mx-auto text-text-mute mb-4" />
            <p className="text-text mb-2">
              {file ? file.name : t('insurancePdfUpload.dragDropAny')}
            </p>
            {/* The certificate import takes the same files, up to the same size. */}
            <p className="text-sm text-text-mute mb-2">{t('registrationImport.fileTypes')}</p>
            <p className="text-sm text-text-mute mb-4">{t('insurancePdfUpload.or')}</p>
            {/* B3/M6/G4(b): the Choose-File affordance is a real focusable <Button> that clicks
                the hidden input's ref, restoring KEYBOARD operability (Tab to the button,
                Enter/Space opens the native picker), the exact pre-B3 trigger retokenized onto
                the primitive. A separate sr-only <label htmlFor> gives the input its accessible
                name so getByLabelText still resolves it (B3). "Retokenize only" does not forbid
                restoring keyboard access + an accessible name; both are net a11y gains. */}
            <Button type="button" variant="secondary" onClick={() => fileInputRef.current?.click()}>
              {t('insurancePdfUpload.chooseFile')}
            </Button>
            <label htmlFor="insurance-pdf-file" className="sr-only">
              {t('insurancePdfUpload.chooseFile')}
            </label>
            <input
              id="insurance-pdf-file"
              ref={fileInputRef}
              type="file"
              accept={ANY_ACCEPT}
              onChange={handleFileChange}
              className="hidden"
            />
          </div>

          {file && (
            <div className="mt-4">
              <Button
                variant="secondary"
                className="w-full"
                loading={uploading}
                disabled={consent !== null}
                onClick={() => void handleUpload()}
              >
                {uploading ? t('insurancePdfUpload.parsing') : t('insurancePdfUpload.parse')}
              </Button>
            </div>
          )}

          {consent !== null && (
            <div className="mt-4">
              <VisionConsentPrompt
                host={consent.host}
                onConfirm={() => void handleUpload(consent)}
                onCancel={() => setConsent(null)}
              />
            </div>
          )}

          {error && (
            <div className="mt-4 p-4 bg-danger/10 border border-danger rounded-lg flex items-start gap-3">
              <AlertTriangle aria-hidden="true" className="w-5 h-5 text-danger flex-shrink-0 mt-0.5" />
              <p className="text-sm text-danger">{error}</p>
            </div>
          )}
        </>
      ) : (
        <>
          {/* Parse Results */}
          <div className="space-y-4">
            {/* Success Message (G4e) */}
            <div className="p-4 bg-success/10 border border-success rounded-lg flex items-start gap-3">
              <CheckCircle aria-hidden="true" className="w-5 h-5 text-success flex-shrink-0 mt-0.5" />
              <div className="flex-1">
                <p className="text-sm font-medium text-success">{t('insurancePdfUpload.parseSuccess')}</p>
              </div>
            </div>

            {/* Warnings (G4e) */}
            {parseResult.warnings.length > 0 && (
              <div className="p-4 bg-warning/10 border border-warning rounded-lg">
                <div className="flex items-start gap-3">
                  <AlertTriangle aria-hidden="true" className="w-5 h-5 text-warning flex-shrink-0 mt-0.5" />
                  <div>
                    <p className="text-sm font-medium text-warning mb-2">{t('insurancePdfUpload.warnings')}</p>
                    <ul className="text-sm text-warning space-y-1">
                      {parseResult.warnings.map((warning, idx) => (
                        <li key={idx}>• {warning}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              </div>
            )}

            {/* Extracted Data. B6: the real Card API fits (no conditional border, no status
                tone), so compose <Card>, not a raw bg-surface-2/border/rounded/p-4 copy. Do
                NOT override its fixed bg/border with competing utilities. padding="sm" ⇒ p-4. */}
            <Card padding="sm">
              <div className="flex items-center justify-between gap-2 mb-3">
                <h3 className="text-sm font-semibold text-text">{t('insurancePdfUpload.extractedData')}</h3>
                <div className="flex items-center gap-2">
                  {parseResult.source && (
                    <Chip tone={parseResult.source === 'llm' ? 'accent' : 'muted'}>
                      {parseResult.source === 'llm'
                        ? t('insurancePdfUpload.readByAi')
                        : readPhoto
                          ? t('insurancePdfUpload.readFromPhoto')
                          : t('insurancePdfUpload.readFromPdf')}
                    </Chip>
                  )}
                  {parseResult.parser_used && (
                    <span className="text-xs text-text-mute">
                      {t('insurancePdfUpload.readBy', {
                        parser: parseResult.parser_used,
                        score: Math.round(parseResult.confidence_score),
                      })}
                    </span>
                  )}
                </div>
              </div>
              <div className="space-y-2 text-sm">
                {Object.entries(parseResult.data).map(([key, value]) => {
                  if (!value) return null
                  const labelKey = INSURANCE_FIELD_KEYS[key]
                  const label = labelKey ? t(labelKey) : humanizeFieldName(key)
                  return (
                    <div key={key} className="flex justify-between items-start py-2 border-b border-border last:border-0">
                      <span className="text-text-mute font-medium">{label}:</span>
                      <div className="flex items-center gap-2">
                        <span className="text-text text-right">{value}</span>
                        {getConfidenceBadge(key)}
                      </div>
                    </div>
                  )
                })}
              </div>
            </Card>

            {parseResult.vehicles.length > 0 && (
              <Card padding="sm">
                <h3 className="text-sm font-semibold text-text mb-3">{t('insurancePdfUpload.vehiclesOnPolicy')}</h3>
                <ul className="space-y-2 text-sm">
                  {parseResult.vehicles.map((vehicle, index) => (
                    <li
                      key={vehicle.vin ?? vehicle.plate ?? index}
                      className="flex justify-between items-center gap-2"
                    >
                      <span className="text-text">
                        {/* A plate match carries the garage's key, which may be a generated one (#226). */}
                        {vehicle.vehicle_name ?? vinForDisplay(vehicle.vin) ?? vehicle.plate}
                      </span>
                      <Chip tone={vehicle.matched ? 'success' : 'muted'}>
                        {vehicle.matched
                          ? vehicle.matched_by === 'plate'
                            ? t('insurancePdfUpload.vehicleMatchedByPlate')
                            : t('insurancePdfUpload.vehicleMatched')
                          : t('insurancePdfUpload.vehicleNotInGarage')}
                      </Chip>
                    </li>
                  ))}
                </ul>
              </Card>
            )}

            {/* Actions */}
            <div className="flex gap-3">
              <Button variant="secondary" className="flex-1" onClick={() => { setParseResult(null); setFile(null) }}>
                {t('insurancePdfUpload.uploadDifferent')}
              </Button>
              <Button variant="primary" className="flex-1" onClick={handleUseData}>
                {t('insurancePdfUpload.useThisData')}
              </Button>
            </div>

            <p className="text-xs text-text-mute text-center">{t('insurancePdfUpload.reviewHint')}</p>
          </div>
        </>
      )}
    </Dialog>
  )
}
