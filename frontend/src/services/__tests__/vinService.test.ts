import { describe, it, expect, vi, beforeEach } from 'vitest'
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'
import { vinService } from '../vinService'
import api from '../api'

// setup.ts stubs axios out; these need the real AxiosError so the rejection
// looks exactly like what the client throws.
vi.unmock('axios')

vi.mock('../api', () => ({
  default: {
    get: vi.fn(),
  },
}))

function refused(status: number, data: unknown): AxiosError {
  const config = { headers: {} } as InternalAxiosRequestConfig
  const response = { status, statusText: '', headers: {}, config, data } as AxiosResponse
  return new AxiosError('refused', 'ERR_BAD_REQUEST', config, null, response)
}

// What GET /vin/validate/{vin} sends for a VIN with an I, O or Q in it.
const REJECTED = {
  valid: false,
  vin: '1HGBH41JXMNI09186',
  error: 'VIN cannot contain the letters I, O, or Q',
}

describe('vinService.validate', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("hands back the server's reason when it turns a VIN down with a 400", async () => {
    vi.mocked(api.get).mockRejectedValue(refused(400, REJECTED))

    await expect(vinService.validate('1HGBH41JXMNI09186')).resolves.toEqual(REJECTED)
  })

  it.each([
    ['a 400 that is not a VIN answer', refused(400, { detail: { detail: 'requires_sign_in' } })],
    ['a 500, even with a VIN-shaped body', refused(500, REJECTED)],
    ['a network error', new AxiosError('Network Error', 'ERR_NETWORK')],
  ])('still throws on %s', async (_label, error) => {
    vi.mocked(api.get).mockRejectedValue(error)

    await expect(vinService.validate('1HGBH41JXMNI09186')).rejects.toBe(error)
  })
})
