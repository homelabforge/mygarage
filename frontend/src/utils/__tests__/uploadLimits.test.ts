import { describe, it, expect } from 'vitest'
import { documentMaxBytes, documentMaxMb, uploadMaxBytes, uploadMaxMb } from '../uploadLimits'

const MB = 1024 * 1024

describe('uploadLimits', () => {
  it('reads each cap from its own key', () => {
    const values = { document_upload_max_bytes: String(40 * MB), upload_max_bytes: String(15 * MB) }
    expect(documentMaxBytes(values)).toBe(40 * MB)
    expect(uploadMaxBytes(values)).toBe(15 * MB)
    expect(documentMaxMb(values)).toBe(40)
    expect(uploadMaxMb(values)).toBe(15)
  })

  it('checks nothing while a cap is unknown, and the hint names no size then', () => {
    for (const values of [{}, { document_upload_max_bytes: null, upload_max_bytes: 'x' }, { document_upload_max_bytes: '', upload_max_bytes: ' ' }]) {
      expect(documentMaxBytes(values)).toBeNull()
      expect(uploadMaxBytes(values)).toBeNull()
      expect(documentMaxMb(values)).toBeNull()
      expect(uploadMaxMb(values)).toBeNull()
    }
  })

  // MYGARAGE_MAX_UPLOAD_SIZE_MB=0 is a cap the server enforces: it refuses every file.
  it('takes a served 0 as a real cap', () => {
    const values = { document_upload_max_bytes: '0', upload_max_bytes: '0' }
    expect(documentMaxBytes(values)).toBe(0)
    expect(uploadMaxBytes(values)).toBe(0)
    expect(documentMaxMb(values)).toBe(0)
    expect(uploadMaxMb(values)).toBe(0)
  })
})
