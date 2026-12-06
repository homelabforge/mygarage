/**
 * Read a workshop invoice, job card or quote into a draft service visit.
 * The server writes nothing; the form fills from the draft.
 */

import api from './api'
import { consentParams } from './registrationCertificateService'
import type { DateFormat } from '@/constants/i18n'
import type { components } from '@/types/api.generated'

export type ServiceInvoiceReadResponse = components['schemas']['ServiceInvoiceReadResponse']
export type ServiceInvoiceDraft = components['schemas']['ServiceInvoiceDraft']
export type ServiceInvoiceDraftLine = components['schemas']['ServiceInvoiceDraftLine']

export const INVOICE_ACCEPT = 'application/pdf,image/jpeg,image/png,image/heic,image/heif,image/webp'

export interface InvoiceReadOptions {
  /** The endpoint the person said yes to (a model outside the household's network). */
  approvedEndpoint?: string | null
  /** The order this page shows dates in; with USD it reads 05/10 as May 10. */
  dateFormat: DateFormat
  /** The currency this page uses (ISO 4217). */
  currencyCode: string
}

export const serviceInvoiceService = {
  async read(vin: string, file: File, options: InvoiceReadOptions): Promise<ServiceInvoiceReadResponse> {
    const form = new FormData()
    form.append('file', file)
    const response = await api.post<ServiceInvoiceReadResponse>(
      `/vehicles/${vin}/service-visits/read-invoice`,
      form,
      {
        headers: { 'Content-Type': 'multipart/form-data' },
        params: {
          date_format: options.dateFormat,
          currency_code: options.currencyCode,
          ...consentParams(options.approvedEndpoint),
        },
      },
    )
    return response.data
  },
}

export default serviceInvoiceService
