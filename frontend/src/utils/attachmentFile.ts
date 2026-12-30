/**
 * What a record's attachment upload takes, checked before the file goes up,
 * and the upload of files held until their record is saved.
 */
import type { TFunction } from 'i18next'
import api from '../services/api'
import { formatAtPrecision } from './numberFormat'
import { megabytes } from './uploadLimits'

// The server's allowed extensions, each with the type a browser gives it.
const MIME_BY_EXTENSION: ReadonlyMap<string, string> = new Map([
  ['.jpg', 'image/jpeg'],
  ['.jpeg', 'image/jpeg'],
  ['.png', 'image/png'],
  ['.gif', 'image/gif'],
  ['.pdf', 'application/pdf'],
])
const ALLOWED_TYPES: ReadonlySet<string> = new Set(MIME_BY_EXTENSION.values())

/** For a file input: the extensions and the types, since some pickers only read one. */
export const ATTACHMENT_ACCEPT = '.jpg,.jpeg,.png,.gif,.pdf,image/jpeg,image/png,image/gif,application/pdf'

// Each upload's own deadline, as the window sticker's: a phone on a dead
// connection can't hold the save, and the files after it still go.
const UPLOAD_TIMEOUT_MS = 120_000

/** A file waiting for its record to exist. */
export interface PendingFile {
  file: File
  /** Passes the attachment upload's checks (a read says; a pick is checked first). */
  attachable: boolean
  /** Ticked to go up when the record saves. */
  attach: boolean
}

/** The suffix as the server reads it: lowercased, and none for a dotfile. */
function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.')
  return dot > 0 ? name.slice(dot).toLowerCase() : ''
}

/**
 * Why the attachment upload would refuse this file, or null when it'd take it.
 * The name AND the type have to pass; an empty type is fine, it's re-typed from
 * the name before it goes. What's inside is still the server's call, and so is
 * the size when `maxBytes` (`uploadMaxBytes`) is null.
 */
export function attachmentProblem(file: File, t: TFunction, maxBytes: number | null): string | null {
  if (maxBytes !== null && file.size > maxBytes) {
    return t('vehicles:serviceVisitAttachmentUpload.errorTooLarge', {
      limit: megabytes(maxBytes),
      size: formatAtPrecision(file.size / 1024 / 1024, 2),
    })
  }
  const typeOk = file.type === '' || ALLOWED_TYPES.has(file.type)
  if (!MIME_BY_EXTENSION.has(extensionOf(file.name)) || !typeOk) {
    return t('vehicles:serviceVisitAttachmentUpload.errorInvalidType')
  }
  return null
}

/**
 * A retyper for one upload's extension list. FormData sends an empty type as
 * application/octet-stream, which the uploads refuse, so an untyped file gets
 * the type its name says. A typed file, or a name the list doesn't know, comes
 * back as the same object.
 */
export function retyperFor(mimeByExtension: ReadonlyMap<string, string>): (file: File) => File {
  // One wrapper per file, so a file read twice is still the same object.
  const retyped = new WeakMap<File, File>()
  return (file) => {
    if (file.type !== '') return file
    const type = mimeByExtension.get(extensionOf(file.name))
    if (!type) return file
    const known = retyped.get(file)
    if (known) return known
    const typed = new File([file], file.name, { type, lastModified: file.lastModified })
    retyped.set(file, typed)
    return typed
  }
}

const retypeAttachment = retyperFor(MIME_BY_EXTENSION)

/** The file with a type the attachment upload takes (see `retyperFor`). */
export function normalizedAttachment(file: File): File {
  return retypeAttachment(file)
}

/**
 * Uploads the ticked, attachable files to a saved record, one at a time. A
 * failed one, or one that runs past its deadline, goes to onFailure and the
 * rest still go.
 */
export async function uploadPendingAttachments(
  files: PendingFile[],
  url: string,
  onFailure: (file: File, err: unknown) => void,
): Promise<void> {
  for (const { file, attachable, attach } of files) {
    if (!attachable || !attach) continue
    const form = new FormData()
    form.append('file', normalizedAttachment(file))
    try {
      await api.post(url, form, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: UPLOAD_TIMEOUT_MS })
    } catch (err) {
      onFailure(file, err)
    }
  }
}

/** A file size for a list row, in the attachment list's own units. */
export function attachmentSize(bytes: number | null | undefined, t: TFunction): string {
  if (!bytes) return t('vehicles:serviceVisitAttachments.unknownSize')
  if (bytes < 1024) return t('vehicles:serviceVisitAttachments.sizeBytes', { size: bytes })
  if (bytes < 1024 * 1024) return t('vehicles:serviceVisitAttachments.sizeKb', { size: formatAtPrecision(bytes / 1024, 1) })
  return t('vehicles:serviceVisitAttachments.sizeMb', { size: formatAtPrecision(bytes / 1024 / 1024, 1) })
}
