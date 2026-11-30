import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, waitFor } from '../../__tests__/test-utils'
import { installDownloadStubs } from '../../__tests__/downloadStubs'

const apiGet = vi.hoisted(() => vi.fn())
vi.mock('../../services/api', () => ({ default: { get: apiGet } }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
const useInsurancePoliciesMock = vi.fn()
vi.mock('@/hooks/queries/useInsuranceRecords', () => ({
  useInsurancePolicies: (status: string) => useInsurancePoliciesMock(status),
}))
// The board's own tests cover the cards; here it only has to show the page's toolbar.
vi.mock('@/components/insurance/PolicyBoard', () => ({
  default: ({ toolbar }: { toolbar?: ReactNode }) => <div>{toolbar}</div>,
}))

import Insurance from '../Insurance'
import { toast } from 'sonner'

beforeEach(() => {
  vi.resetAllMocks()
  // No current policies: past ones still export, so the button stays.
  useInsurancePoliciesMock.mockReturnValue({ data: [], isLoading: false, error: null })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Insurance: CSV export', () => {
  const dl = installDownloadStubs()

  it('fetches the household insurance CSV as a blob and saves it under the server\'s filename', async () => {
    apiGet.mockResolvedValue({
      data: new Blob(['Vehicle\n']),
      headers: { 'content-disposition': 'attachment; filename="mygarage_insurance_20261130.csv"' },
    })
    render(<Insurance />)
    // main: no export button on the page
    fireEvent.click(screen.getByRole('button', { name: 'insurancePolicies.exportCSV' }))
    await waitFor(() => expect(dl.downloads).toEqual(['mygarage_insurance_20261130.csv']))
    expect(apiGet).toHaveBeenCalledWith('/export/insurance/csv', { responseType: 'blob' })
    expect(dl.revoked).toEqual(['blob:x'])
  })

  it('a failed export toasts with the insurance action and saves nothing', async () => {
    apiGet.mockRejectedValue(new Error('boom'))
    render(<Insurance />)
    fireEvent.click(screen.getByRole('button', { name: 'insurancePolicies.exportCSV' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('insurancePolicies.exportAction')
    expect(dl.downloads).toEqual([])
  })
})
