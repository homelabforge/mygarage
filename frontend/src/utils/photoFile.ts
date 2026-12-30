/**
 * What the vehicle photo upload takes, and the type a photo goes up with.
 */
import { retyperFor } from './attachmentFile'

// The server's photo extensions (`allowed_photo_extensions`), each with the type a browser gives it.
const PHOTO_MIME_BY_EXTENSION: ReadonlyMap<string, string> = new Map([
  ['.jpg', 'image/jpeg'],
  ['.jpeg', 'image/jpeg'],
  ['.png', 'image/png'],
  ['.webp', 'image/webp'],
  ['.heic', 'image/heic'],
  ['.heif', 'image/heif'],
])

/** For a file input. The HEIC/HEIF extensions too, since a system without the codec lists them by name only. */
export const PHOTO_ACCEPT = 'image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif'

const retypePhoto = retyperFor(PHOTO_MIME_BY_EXTENSION)

/**
 * The photo with a type the server takes. A HEIC on Windows without the HEIF
 * codec comes with an empty type, and the server refuses it untyped.
 */
export function normalizedPhoto(file: File): File {
  return retypePhoto(file)
}
