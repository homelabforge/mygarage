import { describe, it, expect, vi, beforeEach } from 'vitest'

const apiGet = vi.hoisted(() => vi.fn())
vi.mock('../../services/api', () => ({ default: { get: apiGet } }))

import { downloadExport } from '../downloadExport'

const downloads: string[] = []
const blob = new Blob(['a,b\n'])

beforeEach(() => {
  vi.clearAllMocks()
  downloads.length = 0
  Object.defineProperty(window.URL, 'createObjectURL', { value: vi.fn(() => 'blob:x'), writable: true, configurable: true })
  Object.defineProperty(window.URL, 'revokeObjectURL', { value: vi.fn(), writable: true, configurable: true })
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    downloads.push(this.download)
  })
})

describe('downloadExport', () => {
  it('saves the blob under the Content-Disposition name', async () => {
    apiGet.mockResolvedValue({ data: blob, headers: { 'content-disposition': 'attachment; filename="atv_hours_records_20261130.csv"' } })
    await downloadExport('/export/vehicles/V1/hours/csv', 'hours_records.csv')
    expect(apiGet).toHaveBeenCalledWith('/export/vehicles/V1/hours/csv', { responseType: 'blob' })
    expect(window.URL.createObjectURL).toHaveBeenCalledWith(blob)
    expect(downloads).toEqual(['atv_hours_records_20261130.csv'])
    // The object URL is let go and the anchor doesn't linger in the page.
    expect(window.URL.revokeObjectURL).toHaveBeenCalledWith('blob:x')
    expect(document.querySelector('a[download]')).toBeNull()
  })

  it('falls back to the given name when the header is missing', async () => {
    apiGet.mockResolvedValue({ data: blob, headers: {} })
    await downloadExport('/export/vehicles/V1/hours/csv', 'hours_records.csv')
    expect(downloads).toEqual(['hours_records.csv'])
  })

  it('throws a failed fetch to the caller and downloads nothing', async () => {
    apiGet.mockRejectedValue(new Error('boom'))
    await expect(downloadExport('/export/vehicles/V1/hours/csv', 'hours_records.csv')).rejects.toThrow('boom')
    expect(downloads).toEqual([])
  })
})
