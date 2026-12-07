/**
 * "Read invoice" on the service visit form: a workshop invoice, job card or
 * quote (PDF or photo) is read by the configured AI model into a draft the
 * form fills from. Nothing is saved here; the person checks and saves.
 */

import { useLayoutEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { FileText, AlertTriangle } from 'lucide-react'
import { Button } from './ui'
import VisionConsentPrompt from './VisionConsentPrompt'
import { isAiNotConfigured, visionConsentAsk, type FileConsentAsk } from '../services/registrationCertificateService'
import {
  INVOICE_ACCEPT,
  serviceInvoiceService,
  type ServiceInvoiceReadResponse,
} from '../services/serviceInvoiceService'
import { getActionErrorMessage, isPhotoTooLarge, isReadTimedOut } from '../utils/httpErrorHandler'
import { normalizedAttachment } from '../utils/attachmentFile'
import { getActiveDateOrder } from '../constants/i18n'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'

interface ServiceInvoiceReaderProps {
  vin: string
  disabled?: boolean
  /** Called with the read draft and the file it came from. */
  onRead: (result: ServiceInvoiceReadResponse, file: File) => void
}

export default function ServiceInvoiceReader({ vin, disabled, onRead }: ServiceInvoiceReaderProps): React.JSX.Element {
  const { t } = useTranslation('forms')
  const inputRef = useRef<HTMLInputElement>(null)
  const [reading, setReading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [consent, setConsent] = useState<FileConsentAsk | null>(null)
  const { currencyCode } = useCurrencyPreference()
  // A read takes up to a minute and a half: the form may have changed while
  // it ran, so it's handed to the form's latest onRead, not the one the read
  // started under. Synced in a layout effect so render never touches it.
  const onReadRef = useRef(onRead)
  useLayoutEffect(() => {
    onReadRef.current = onRead
  })

  const read = async (file: File, approvedEndpoint: string | null = null): Promise<void> => {
    setError(null)
    setReading(true)
    try {
      // The order the page shows dates in, as the PDF reports send it: the
      // server can't know it when auth is off.
      const result = await serviceInvoiceService.read(vin, file, {
        approvedEndpoint,
        dateFormat: getActiveDateOrder(),
        currencyCode,
      })
      onReadRef.current(result, file)
    } catch (err) {
      const asked = visionConsentAsk(err)
      if (asked !== null) {
        setConsent({ ...asked, file })
      } else if (isAiNotConfigured(err)) {
        setError(t('service.invoiceAiOff'))
      } else if (isPhotoTooLarge(err)) {
        setError(t('service.invoicePhotoTooLarge'))
      } else if (isReadTimedOut(err)) {
        setError(t('common:errors.readTimedOut'))
      } else {
        setError(getActionErrorMessage(err, t('service.readInvoiceAction')))
      }
    } finally {
      setReading(false)
      if (inputRef.current) inputRef.current.value = ''
    }
  }

  return (
    <div className="space-y-2 rounded-panel border border-border bg-surface-2/40 p-3">
      <div className="flex flex-wrap items-center gap-3">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          icon={FileText}
          loading={reading}
          disabled={disabled || reading}
          onClick={() => inputRef.current?.click()}
        >
          {t('service.readInvoice')}
        </Button>
        <p className="text-xs text-text-mute flex-1 min-w-[12rem]">
          {reading ? t('service.readingInvoice') : t('service.readInvoiceHint')}
        </p>
        <input
          ref={inputRef}
          type="file"
          accept={INVOICE_ACCEPT}
          className="hidden"
          aria-label={t('service.readInvoice')}
          data-testid="service-invoice-file"
          onChange={(e) => {
            const file = e.target.files?.[0]
            // Typed from its name when it has none, so the read can call it attachable.
            if (file) void read(normalizedAttachment(file))
          }}
        />
      </div>
      {consent && (
        <VisionConsentPrompt
          host={consent.host}
          body={t('service.invoiceConsentBody')}
          onCancel={() => setConsent(null)}
          onConfirm={() => {
            const { file, endpoint } = consent
            setConsent(null)
            void read(file, endpoint)
          }}
        />
      )}
      {error && (
        <p role="alert" className="flex items-center gap-2 text-sm text-danger">
          <AlertTriangle aria-hidden="true" className="h-4 w-4 shrink-0" />
          {error}
        </p>
      )}
    </div>
  )
}
