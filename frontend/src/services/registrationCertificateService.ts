/**
 * The registration certificate import (#211): read a carte grise (or any EU
 * certificate) before a vehicle exists, or store and apply it on one.
 */

import api from './api'
import { statusDetail } from '../utils/httpErrorHandler'
import type { components } from '@/types/api.generated'

export type RegistrationParseResponse = components['schemas']['RegistrationParseResponse']
export type RegistrationImportResponse = components['schemas']['RegistrationImportResponse']
export type SuggestedTaxRecord = components['schemas']['SuggestedTaxRecord']

/** The 409 code the reader answers with when a photo needs a vision model nobody configured. */
export const AI_READING_NOT_CONFIGURED = 'ai_reading_not_configured'

export const CERTIFICATE_ACCEPT = 'application/pdf,image/jpeg,image/png,image/heic,image/heif'
export const CERTIFICATE_MIME_TYPES = ['application/pdf', 'image/jpeg', 'image/png', 'image/heic', 'image/heif']
export const CERTIFICATE_MAX_BYTES = 25 * 1024 * 1024

/** The 409 code the reader answers with before sending a document to a
 *  vision model outside the household's network: the person says yes first. */
export const VISION_CONSENT_REQUIRED = 'vision_consent_required'

const conflictDetail = (error: unknown): unknown => statusDetail(error, 409)

/** Duck-typed on the response, like `httpErrorHandler`: no axios class check. */
export function isAiNotConfigured(error: unknown): boolean {
  return conflictDetail(error) === AI_READING_NOT_CONFIGURED
}

/** What the server asked consent for: the host to show the person, and the
 *  endpoint a yes carries back. A yes names that endpoint, so a settings
 *  change between the question and the answer asks again. */
export interface VisionConsentAsk {
  host: string
  endpoint: string
}

/** The question about one file, which a yes sends again. */
export interface FileConsentAsk extends VisionConsentAsk {
  file: File
}

/** The consent the server asked for; else null. */
export function visionConsentAsk(error: unknown): VisionConsentAsk | null {
  const detail = conflictDetail(error)
  if (!detail || typeof detail !== 'object') return null
  const { code, host, endpoint } = detail as { code?: unknown; host?: unknown; endpoint?: unknown }
  if (code !== VISION_CONSENT_REQUIRED) return null
  return { host: typeof host === 'string' ? host : '', endpoint: typeof endpoint === 'string' ? endpoint : '' }
}

/** The query a read carries once the person said yes to `endpoint`. */
export function consentParams(endpoint: string | null | undefined): { approved_endpoint?: string } {
  return endpoint ? { approved_endpoint: endpoint } : {}
}

/** A PDF is read from its own text when it has one; a photo needs the vision model. */
export function isPdf(file: File): boolean {
  return file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf')
}

export interface ImportOptions {
  /** Replace values already set on the vehicle (never the VIN). */
  overwrite?: boolean
  /** The endpoint the person said yes to sending the file to (outside the network). */
  approvedEndpoint?: string | null
  /** The parse route's token for this same file. */
  parseToken?: string | null
  /** The suggested tax records to create, by certificate code. */
  taxCodes?: string[]
}

export const registrationCertificateService = {
  /** Read a certificate and get what it would fill. Writes nothing. */
  async parse(
    file: File,
    country?: string | null,
    approvedEndpoint: string | null = null,
  ): Promise<RegistrationParseResponse> {
    const form = new FormData()
    form.append('file', file)
    const params = {
      ...(country ? { country } : {}),
      ...consentParams(approvedEndpoint),
    }
    const response = await api.post<RegistrationParseResponse>('/registration-certificate/parse', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
      params: Object.keys(params).length > 0 ? params : undefined,
    })
    return response.data
  },

  /**
   * Store the certificate on the vehicle, fill its empty fields, keep X.1 as
   * the next inspection's deadline and create the suggested taxes named in `taxCodes`. With the parse
   * route's `parseToken` for this same file, the server reuses that read
   * instead of reading the file again; it never takes parsed values from here.
   */
  async importForVehicle(
    vin: string,
    file: File,
    options: ImportOptions = {},
  ): Promise<RegistrationImportResponse> {
    const form = new FormData()
    form.append('file', file)
    if (options.parseToken) form.append('parse_token', options.parseToken)
    for (const code of options.taxCodes ?? []) form.append('tax_codes', code)
    const params = {
      ...(options.overwrite ? { overwrite: true } : {}),
      ...consentParams(options.approvedEndpoint),
    }
    const response = await api.post<RegistrationImportResponse>(
      `/vehicles/${vin}/registration-certificate`,
      form,
      {
        headers: { 'Content-Type': 'multipart/form-data' },
        params: Object.keys(params).length > 0 ? params : undefined,
      }
    )
    return response.data
  },
}

export default registrationCertificateService
