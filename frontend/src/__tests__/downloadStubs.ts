/**
 * jsdom has no object URLs and logs "not implemented" on an anchor click, so
 * download tests stub both. These are plain functions, not mocks, so a
 * resetAllMocks or restoreAllMocks elsewhere can't quietly undo them.
 */
import { afterEach, beforeEach } from 'vitest'

/** What the stubbed downloads saw, oldest first. */
export type DownloadRecord = {
  /** The filename each clicked anchor would've saved under. */
  downloads: string[]
  /** Each blob handed to createObjectURL. */
  blobs: Blob[]
  /** Each object URL let go. */
  revoked: string[]
}

/** The object URL every stubbed createObjectURL hands back. */
export const STUB_OBJECT_URL = 'blob:x'

const URL_PROPS = ['createObjectURL', 'revokeObjectURL'] as const

/** Stubs object URLs and anchor clicks until the returned restore runs. */
export function stubDownloads(record: DownloadRecord): () => void {
  const savedUrl = URL_PROPS.map((name) => Object.getOwnPropertyDescriptor(window.URL, name))
  const savedClick = Object.getOwnPropertyDescriptor(HTMLAnchorElement.prototype, 'click')

  const define = (target: object, name: string, value: unknown): void => {
    Object.defineProperty(target, name, { value, writable: true, configurable: true })
  }
  define(window.URL, 'createObjectURL', (blob: Blob): string => {
    record.blobs.push(blob)
    return STUB_OBJECT_URL
  })
  define(window.URL, 'revokeObjectURL', (url: string): void => {
    record.revoked.push(url)
  })
  define(HTMLAnchorElement.prototype, 'click', function (this: HTMLAnchorElement): void {
    record.downloads.push(this.download)
  })

  return (): void => {
    URL_PROPS.forEach((name, i) => {
      const saved = savedUrl[i]
      if (saved) Object.defineProperty(window.URL, name, saved)
      else delete (window.URL as unknown as Record<string, unknown>)[name]
    })
    if (savedClick) Object.defineProperty(HTMLAnchorElement.prototype, 'click', savedClick)
    else delete (HTMLAnchorElement.prototype as unknown as Record<string, unknown>).click
  }
}

/**
 * Stubs downloads for every test in the enclosing file or describe and puts
 * the originals back after each. The record's lists start empty each test.
 */
export function installDownloadStubs(): DownloadRecord {
  const record: DownloadRecord = { downloads: [], blobs: [], revoked: [] }
  let restore = (): void => {}
  beforeEach(() => {
    record.downloads.length = 0
    record.blobs.length = 0
    record.revoked.length = 0
    restore = stubDownloads(record)
  })
  afterEach(() => restore())
  return record
}
