import { describe, it, expect, vi } from 'vitest'
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'
import { render, screen, fireEvent } from '../../__tests__/test-utils'
import VINInput from '../VINInput'
import api from '@/services/api'

// Goes through the real vinService, so the field sees the 400 exactly the way
// the server sends it. Mocking vinService.validate is how this bug hid.
vi.unmock('axios')

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

vi.mock('@/hooks/useResolvedCountry', () => ({
  useResolvedCountry: () => 'US',
}))

const REASON = 'VIN cannot contain the letters I, O, or Q'

function refused(status: number, data: unknown): AxiosError {
  const config = { headers: {} } as InternalAxiosRequestConfig
  const response = { status, statusText: '', headers: {}, config, data } as AxiosResponse
  return new AxiosError('refused', 'ERR_BAD_REQUEST', config, null, response)
}

describe('VINInput with a VIN the server turns down', () => {
  it("shows the server's reason, not the generic failure", async () => {
    vi.mocked(api.get).mockImplementation((url: string) => {
      if (url.startsWith('/vin/validate/')) {
        return Promise.reject(refused(400, { valid: false, vin: '1HGBH41JXMNI09186', error: REASON }))
      }
      return Promise.resolve({ data: { available: ['nhtsa'], preferred: 'nhtsa' } })
    })

    render(<VINInput value="" onChange={vi.fn()} />)
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '1HGBH41JXMNI09186' } })

    expect(await screen.findByText(REASON)).toBeInTheDocument()
    expect(screen.queryByText('vinInput.validateFailed')).not.toBeInTheDocument()
    expect(api.get).toHaveBeenCalledWith('/vin/validate/1HGBH41JXMNI09186')
  })
})
