import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'

const apiGet = vi.hoisted(() => vi.fn())
vi.mock('../../services/api', () => ({ default: { get: apiGet } }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import { toast } from 'sonner'
import { useDownloadExport } from '../useDownloadExport'
import { installDownloadStubs } from '../../__tests__/downloadStubs'

const dl = installDownloadStubs()

beforeEach(() => {
  vi.resetAllMocks()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('useDownloadExport', () => {
  it('is busy while the file comes down, then saves it and resolves true', async () => {
    let answer: (value: unknown) => void = () => {}
    apiGet.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const { result } = renderHook(() => useDownloadExport('/export/vehicles/V1/tax/csv', 'tax_records.csv', 'export'))
    expect(result.current.exporting).toBe(false)

    let done: Promise<boolean> = Promise.resolve(false)
    act(() => { done = result.current.run() })
    await waitFor(() => expect(result.current.exporting).toBe(true))

    await act(async () => {
      answer({ data: new Blob(['x']), headers: {} })
      expect(await done).toBe(true)
    })
    expect(result.current.exporting).toBe(false)
    expect(apiGet).toHaveBeenCalledWith('/export/vehicles/V1/tax/csv', { responseType: 'blob' })
    expect(dl.downloads).toEqual(['tax_records.csv'])
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('passes its options through to the download', async () => {
    apiGet.mockResolvedValue({ data: new Blob(['x']), headers: { 'content-disposition': 'attachment; filename="server.pdf"' } })
    const { result } = renderHook(() =>
      useDownloadExport('/supplies/1/purchases/2/receipt', 'receipt-2.pdf', 'download', { ignoreServerFilename: true }),
    )
    await act(async () => { await result.current.run() })
    expect(dl.downloads).toEqual(['receipt-2.pdf'])
  })

  it('toasts a failure with the caller\'s action, resolves false and frees the button', async () => {
    apiGet.mockRejectedValue(new Error('boom'))
    const { result } = renderHook(() => useDownloadExport('/export/vehicles/V1/tax/csv', 'tax_records.csv', 'taxList.exportAction'))
    let ok = true
    await act(async () => { ok = await result.current.run() })
    expect(ok).toBe(false)
    expect(result.current.exporting).toBe(false)
    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('taxList.exportAction')
    expect(dl.downloads).toEqual([])
  })

  it('tells a rate-limited export to wait, though the blob hides the reason', async () => {
    // Exports are limited to a few a minute, and responseType blob leaves the 429's JSON unread.
    apiGet.mockRejectedValue({
      isAxiosError: true,
      message: 'Request failed with status code 429',
      response: { status: 429, data: new Blob(['{"detail":"Too many requests. Try again later."}']) },
    })
    const { result } = renderHook(() => useDownloadExport('/export/vehicles/V1/tax/csv', 'tax_records.csv', 'export'))
    await act(async () => { await result.current.run() })
    expect(toast.error).toHaveBeenCalledWith('Failed to export. Too many requests. Please wait and try again.')
  })
})
