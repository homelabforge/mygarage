/**
 * The upload caps the server enforces, served read-only with the public
 * settings so any user's form checks the real limit (B5-7).
 */

/** Documents and window stickers (`MYGARAGE_MAX_DOCUMENT_SIZE_MB`). */
export const DOCUMENT_MAX_BYTES_KEY = 'document_upload_max_bytes'
/** Photos and attachments (`MYGARAGE_MAX_UPLOAD_SIZE_MB`). */
export const UPLOAD_MAX_BYTES_KEY = 'upload_max_bytes'

type PublicValues = Readonly<Record<string, string | null | undefined>>

function capFrom(values: PublicValues, key: string): number | null {
  const bytes = Number(values[key])
  return Number.isFinite(bytes) && bytes > 0 ? bytes : null
}

/** The document cap in bytes, or null when the public settings didn't say (the server still checks). */
export function documentMaxBytes(values: PublicValues): number | null {
  return capFrom(values, DOCUMENT_MAX_BYTES_KEY)
}

/** The photo and attachment cap in bytes, or null when the public settings didn't say. */
export function uploadMaxBytes(values: PublicValues): number | null {
  return capFrom(values, UPLOAD_MAX_BYTES_KEY)
}

/** Whole megabytes for the message, as the server's own limit is set. */
export function megabytes(bytes: number): number {
  return Math.round(bytes / (1024 * 1024))
}

/** The document cap a hint names: the server's, or its default until the settings load. */
export function documentMaxMb(values: PublicValues): number {
  return megabytes(documentMaxBytes(values) ?? 25 * 1024 * 1024)
}

/** The photo and attachment cap a hint names, the same way. */
export function uploadMaxMb(values: PublicValues): number {
  return megabytes(uploadMaxBytes(values) ?? 10 * 1024 * 1024)
}
