import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const apiGet = vi.hoisted(() => vi.fn())
vi.mock('../../services/api', () => ({ default: { get: apiGet } }))

import { downloadExport } from '../downloadExport'
import { installDownloadStubs, STUB_OBJECT_URL } from '../../__tests__/downloadStubs'

const dl = installDownloadStubs()
const blob = new Blob(['a,b\n'])
const SERVER_NAME = { 'content-disposition': 'attachment; filename="atv_hours_records_20261130.csv"' }

beforeEach(() => {
  // A reset, not a clear: one test's mockResolvedValue mustn't answer the next.
  vi.resetAllMocks()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('downloadExport', () => {
  it('saves the blob under the Content-Disposition name', async () => {
    apiGet.mockResolvedValue({ data: blob, headers: SERVER_NAME })
    await downloadExport('/export/vehicles/V1/hours/csv', 'hours_records.csv')
    expect(apiGet).toHaveBeenCalledWith('/export/vehicles/V1/hours/csv', { responseType: 'blob' })
    expect(dl.blobs).toEqual([blob])
    expect(dl.downloads).toEqual(['atv_hours_records_20261130.csv'])
    // The object URL is let go and the anchor doesn't linger in the page.
    expect(dl.revoked).toEqual([STUB_OBJECT_URL])
    expect(document.querySelector('a[download]')).toBeNull()
  })

  it('takes a bare, unquoted server name too', async () => {
    apiGet.mockResolvedValue({ data: blob, headers: { 'content-disposition': 'attachment; filename=service_history_x_20261130.pdf' } })
    await downloadExport('/vehicles/V1/reports/service-history-pdf', 'fallback.pdf')
    expect(dl.downloads).toEqual(['service_history_x_20261130.pdf'])
  })

  it('falls back to the given name when the header is missing', async () => {
    apiGet.mockResolvedValue({ data: blob, headers: {} })
    await downloadExport('/export/vehicles/V1/hours/csv', 'hours_records.csv')
    expect(dl.downloads).toEqual(['hours_records.csv'])
  })

  it('keeps the caller\'s name when told to, even with a server name', async () => {
    apiGet.mockResolvedValue({ data: blob, headers: SERVER_NAME })
    await downloadExport('/documents/5/download', 'policy.pdf', { ignoreServerFilename: true })
    expect(dl.downloads).toEqual(['policy.pdf'])
  })

  it('hands query params to axios', async () => {
    apiGet.mockResolvedValue({ data: blob, headers: {} })
    await downloadExport('/analytics/garage/export', 'garage.pdf', { params: { locale: 'en-US', year: 2026 } })
    expect(apiGet).toHaveBeenCalledWith('/analytics/garage/export', {
      responseType: 'blob',
      params: { locale: 'en-US', year: 2026 },
    })
    expect(dl.downloads).toEqual(['garage.pdf'])
  })

  it('throws a failed fetch to the caller and downloads nothing', async () => {
    apiGet.mockRejectedValue(new Error('boom'))
    await expect(downloadExport('/export/vehicles/V1/hours/csv', 'hours_records.csv')).rejects.toThrow('boom')
    expect(dl.downloads).toEqual([])
  })
})
