import { describe, it, expect, vi, beforeEach } from 'vitest'
import vehicleService from '../vehicleService'
import api from '../api'

vi.mock('../api', () => ({
  default: {
    put: vi.fn(),
    get: vi.fn(),
    post: vi.fn(),
  },
}))

// The wizard's photos go through here, so an untyped HEIC needs its type here too.
describe('vehicleService.uploadPhoto', () => {
  beforeEach(() => vi.clearAllMocks())

  const sentFile = (): File => (vi.mocked(api.post).mock.calls[0][1] as FormData).get('file') as File

  it('posts a HEIC the browser left untyped as image/heic', async () => {
    vi.mocked(api.post).mockResolvedValue({ data: { filename: 'x.heic' } })
    await vehicleService.uploadPhoto('TEST123', new File(['heic'], 'IMG_0412.heic', { type: '' }))

    expect(vi.mocked(api.post).mock.calls[0][0]).toBe('/vehicles/TEST123/photos')
    expect(sentFile().type).toBe('image/heic')
    expect(sentFile().name).toBe('IMG_0412.heic')
  })

  it('posts a typed photo as it is', async () => {
    vi.mocked(api.post).mockResolvedValue({ data: { filename: 'x.jpg' } })
    const photo = new File(['jpg'], 'front.jpg', { type: 'image/jpeg' })
    await vehicleService.uploadPhoto('TEST123', photo)

    expect(sentFile()).toBe(photo)
  })
})

describe('vehicleService.setMainPhoto', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('calls PUT /vehicles/{vin}/photos/main with filename query param', async () => {
    const mockVehicle = { vin: 'TEST123', make: 'Honda', model: 'Civic' }
    vi.mocked(api.put).mockResolvedValue({ data: mockVehicle })

    await vehicleService.setMainPhoto('TEST123', 'photo1.jpg')

    expect(api.put).toHaveBeenCalledWith(
      '/vehicles/TEST123/photos/main',
      null,
      { params: { filename: 'photo1.jpg' } }
    )
  })

  it('returns the vehicle response', async () => {
    const mockVehicle = { vin: 'TEST123', main_photo: 'photo1.jpg' }
    vi.mocked(api.put).mockResolvedValue({ data: mockVehicle })

    const result = await vehicleService.setMainPhoto('TEST123', 'photo1.jpg')

    expect(result).toEqual(mockVehicle)
  })
})

describe('vehicleService.getDetailStats', () => {
  beforeEach(() => vi.clearAllMocks())

  it('GETs /vehicles/{vin}/detail-stats and returns the stats', async () => {
    const stats = {
      overdue_count: 3, upcoming_count: 2, due_soon_count: 0,
      latest_odometer_km: '160000.00', latest_odometer_date: '2026-07-01',
      last_service_date: '2026-06-15', last_fillup_date: '2026-07-10',
      spent_this_year: '1234.50', year: 2026,
    }
    vi.mocked(api.get).mockResolvedValue({ data: stats })
    const result = await vehicleService.getDetailStats('TEST12345678901234')
    expect(api.get).toHaveBeenCalledWith('/vehicles/TEST12345678901234/detail-stats')
    expect(result).toEqual(stats)
  })
})
