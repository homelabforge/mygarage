import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { toast } from 'sonner'
import type { LiveLinkDevice } from '@/types/livelink'
import type { PresetInfo } from '@/types/livelinkTopicMap'
import settingsEn from '../../../../locales/en/settings.json'

// The delete prompt renders the way en reads, since what name it shows is
// the point of a test below. Every other key stays bare, like the global mock.
vi.mock('react-i18next', () => {
  const t = (key: string, options?: Record<string, unknown>): string =>
    key === 'integrations.confirmDeleteSensor'
      ? settingsEn.integrations.confirmDeleteSensor.replace('{{name}}', String(options?.name))
      : key
  return {
    useTranslation: () => ({ t, i18n: { language: 'en', changeLanguage: () => Promise.resolve() } }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

const svc = vi.hoisted(() => ({
  getDeviceReadings: vi.fn(),
  updateDevice: vi.fn(),
  deleteDevice: vi.fn(),
  listTopicMaps: vi.fn(),
}))
vi.mock('@/services/livelinkService', () => ({ livelinkService: svc }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// Who's looking, read through the real useCanManageInstance.
const auth = vi.hoisted(() => ({ isAdmin: true, authMode: 'local' }))
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => auth }))
// The list has its own suite; here only what the block hands it matters.
vi.mock('../DeviceReadingsList', () => ({
  default: ({ sensorLabel, compact }: { sensorLabel?: string; compact?: boolean }) => (
    <p>
      readings for {sensorLabel} {compact ? 'compact' : 'full'}
    </p>
  ),
}))

// Its own suite too: here, that it gets the readings and a save reloads them.
// `data-lines` says which lines the readings it got offer.
vi.mock('../SensorAlerts', () => ({
  default: ({ readings, sensorLabel, onSaved }: { readings: { alert_lines?: string[] }[]; sensorLabel?: string; onSaved: () => void }) => (
    <button type="button" onClick={onSaved} data-lines={readings.map((r) => (r.alert_lines ?? []).join('+')).join(',')}>
      alerts for {sensorLabel} over {readings.length}
    </button>
  ),
}))

import SensorBlock from '../SensorBlock'
import { Drawer } from '../../../ui'
import { answerConfirm, escapeConfirm, withConfirm } from '../../../../__tests__/confirmHelpers'
import { deferred } from '../../../../__tests__/deferred'
import type { DeviceReadingsResponse } from '@/types/livelink'

const VEHICLE = { vin: '4EZFD3821P6080615', nickname: 'Durango', year: 2023, make: 'KZ', model: 'Durango' }
const PRESET: PresetInfo = {
  name: 'mopeka',
  title: 'Mopeka',
  description: 'Mopeka Pro Check tank sensors.',
  kind: 'generic_mqtt',
  readings: [],
  contents: ['propane', 'fresh_water', 'grey_water', 'black_water'],
  default_contents: 'propane',
}
const sensor = (overrides: Partial<LiveLinkDevice> = {}): LiveLinkDevice =>
  ({
    device_id: 'mopeka-t1',
    kind: 'generic_mqtt',
    label: 'Front tank',
    vin: VEHICLE.vin,
    preset_key: 'mopeka',
    tank_contents: 'propane',
    enabled: true,
    device_status: 'unknown',
    ...overrides,
  }) as unknown as LiveLinkDevice

type OnChanged = (updated?: LiveLinkDevice) => void

const block = (device: LiveLinkDevice, preset: PresetInfo, onChanged: OnChanged) => (
  <SensorBlock device={device} preset={preset} vehicles={[VEHICLE as never]} onChanged={onChanged} />
)

const renderBlock = (device = sensor(), preset = PRESET) => {
  const onChanged = vi.fn<OnChanged>()
  const view = render(block(device, preset, onChanged), { wrapper: withConfirm })
  return { onChanged, rerender: (next: LiveLinkDevice) => view.rerender(block(next, preset, onChanged)) }
}

/** Stands in for PresetDrawer: the device a save hands up replaces the one shown. */
const renderInDrawer = (device = sensor()) => {
  const shown = renderBlock(device)
  shown.onChanged.mockImplementation((updated) => {
    if (updated) shown.rerender(updated)
  })
  return shown
}

/** The level's readings, offering `lines` as its alert lines. */
const levelReadings = (lines: string[]): DeviceReadingsResponse =>
  ({
    device_id: 'mopeka-t1',
    vin: VEHICLE.vin,
    online: true,
    readings: [{ param_key: 'PROPANE_T1_LEVEL_PCT', alert_lines: lines }],
  }) as unknown as DeviceReadingsResponse

const contentsPicker = (): HTMLElement | null => screen.queryByRole('combobox', { name: 'integrations.tankContentsFor' })

beforeEach(() => {
  vi.clearAllMocks()
  auth.isAdmin = true
  auth.authMode = 'local'
  svc.getDeviceReadings.mockResolvedValue({ device_id: 'mopeka-t1', vin: VEHICLE.vin, online: true, readings: [] })
  // The PUT answers with the device as it now stands, like the server.
  svc.updateDevice.mockImplementation((_id: string, change: Partial<LiveLinkDevice>) => Promise.resolve(sensor(change)))
  svc.deleteDevice.mockResolvedValue(undefined)
  svc.listTopicMaps.mockResolvedValue([])
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SensorBlock', () => {
  it('names the sensor and hands its readings over compactly', async () => {
    renderBlock()

    expect(screen.getByRole('heading', { name: /Front tank/ })).toBeInTheDocument()
    expect(await screen.findByText('readings for Front tank compact')).toBeInTheDocument()
  })

  it.each([
    [{ vin: null }, true, 'integrations.sourceVehicleUnset'],
    [{}, true, 'integrations.statusReceiving'],
    [{}, false, 'integrations.sensorNoData'],
  ])('states its own status (%j, online=%s)', async (overrides, online, word) => {
    svc.getDeviceReadings.mockResolvedValue({ device_id: 'mopeka-t1', vin: null, online, readings: [] })
    renderBlock(sensor(overrides as Partial<LiveLinkDevice>))

    // "Not linked" is also the vehicle picker's empty option; the status is
    // the one that is not an <option>.
    const found = await screen.findAllByText(word)
    expect(found.filter((el) => el.tagName !== 'OPTION')).toHaveLength(1)
  })

  it('reads neutral while its readings load, not "no recent readings"', () => {
    svc.getDeviceReadings.mockReturnValue(new Promise(() => {}))
    renderBlock()

    expect(screen.queryByText('integrations.sensorNoData')).not.toBeInTheDocument()
    expect(screen.getByText('integrations.sensorStatusLoading')).toHaveClass('text-text-mute')
  })

  it('says the readings failed to load, not that the sensor is quiet', async () => {
    svc.getDeviceReadings.mockRejectedValue(new Error('boom'))
    renderBlock()

    // The body's own error line shows once the load has failed.
    await screen.findByText('integrations.readingsLoadError')
    expect(screen.queryByText('integrations.sensorNoData')).not.toBeInTheDocument()
    expect(screen.getByText('integrations.sensorStatusFailed')).toBeInTheDocument()
  })

  it('hands its readings to the alert lines, and reloads them after a save', async () => {
    const readings = [{ param_key: 'PROPANE_T1_LEVEL_PCT' }, { param_key: 'PROPANE_T1_TEMP_C' }]
    svc.getDeviceReadings.mockResolvedValue({ device_id: 'mopeka-t1', vin: VEHICLE.vin, online: true, readings })
    renderBlock()

    fireEvent.click(await screen.findByRole('button', { name: 'alerts for Front tank over 2' }))

    await waitFor(() => expect(svc.getDeviceReadings).toHaveBeenCalledTimes(2))
  })

  it('renames the sensor and refreshes its readings, whose names follow', async () => {
    const { onChanged } = renderBlock()
    await screen.findByText('readings for Front tank compact')

    fireEvent.click(screen.getByRole('button', { name: 'integrations.renameSensor' }))
    fireEvent.change(screen.getByLabelText('integrations.sensorName'), { target: { value: 'Rear tank' } })
    fireEvent.click(screen.getByRole('button', { name: 'forms:modal.livelink.save' }))

    await waitFor(() => expect(svc.updateDevice).toHaveBeenCalledWith('mopeka-t1', { label: 'Rear tank' }))
    expect(onChanged).toHaveBeenCalledWith(expect.objectContaining({ device_id: 'mopeka-t1', label: 'Rear tank' }))
    await waitFor(() => expect(svc.getDeviceReadings).toHaveBeenCalledTimes(2))
  })

  it('cannot save a blank name', async () => {
    // Every reading is named after the sensor.
    renderBlock()
    await screen.findByText('readings for Front tank compact')

    fireEvent.click(screen.getByRole('button', { name: 'integrations.renameSensor' }))
    fireEvent.change(screen.getByLabelText('integrations.sensorName'), { target: { value: '   ' } })

    expect(screen.getByRole('button', { name: 'forms:modal.livelink.save' })).toBeDisabled()
  })

  it('links it to a vehicle, and unlinks with an empty VIN', async () => {
    renderBlock()
    const picker = await screen.findByRole('combobox', { name: 'integrations.sourceVehicleFor' })

    fireEvent.change(picker, { target: { value: '' } })

    await waitFor(() => expect(svc.updateDevice).toHaveBeenCalledWith('mopeka-t1', { vin: '' }))
  })

  it('deletes after confirmation', async () => {
    const { onChanged } = renderBlock()

    fireEvent.click(await screen.findByRole('button', { name: 'integrations.deleteSensor' }))
    await answerConfirm('confirm', 'Delete Front tank and all of its readings? This cannot be undone.')

    await waitFor(() => expect(svc.deleteDevice).toHaveBeenCalledWith('mopeka-t1'))
    // No device to hand up: the drawer reloads its list.
    expect(onChanged).toHaveBeenCalledWith()
  })

  it('names a sensor with a stored blank label by its device id in the delete prompt', async () => {
    // A name cleared before blanks were stored as null is still '' in the row.
    renderBlock(sensor({ label: '' }))

    fireEvent.click(await screen.findByRole('button', { name: 'integrations.deleteSensor' }))

    await answerConfirm('cancel', 'Delete mopeka-t1 and all of its readings? This cannot be undone.')
  })

  it('keeps the sensor when the confirmation is declined', async () => {
    renderBlock()

    fireEvent.click(await screen.findByRole('button', { name: 'integrations.deleteSensor' }))
    await answerConfirm('cancel')

    expect(svc.deleteDevice).not.toHaveBeenCalled()
  })

  // Regression pin: the block lives in the preset drawer, and Escape on its
  // confirm must close the confirm only.
  it('Escape closes the delete confirm and leaves the host drawer open', async () => {
    const onClose = vi.fn()
    render(
      <Drawer open onClose={onClose} title="Host drawer">
        <SensorBlock device={sensor()} preset={PRESET} vehicles={[VEHICLE as never]} onChanged={vi.fn()} />
      </Drawer>,
      { wrapper: withConfirm },
    )

    fireEvent.click(await screen.findByRole('button', { name: 'integrations.deleteSensor' }))
    await escapeConfirm()

    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: 'Host drawer' })).toBeInTheDocument()
    expect(svc.deleteDevice).not.toHaveBeenCalled()
  })

  it('lets an admin change what the tank holds through PUT, then reloads the readings whose lines may have reset', async () => {
    const { onChanged } = renderBlock()
    await screen.findByText('readings for Front tank compact')
    const picker = contentsPicker()!

    expect(picker).toHaveValue('propane')
    expect(screen.getByText('integrations.tankContentsHint')).toBeInTheDocument()
    fireEvent.change(picker, { target: { value: 'grey_water' } })

    await waitFor(() => expect(svc.updateDevice).toHaveBeenCalledWith('mopeka-t1', { tank_contents: 'grey_water' }))
    expect(svc.updateDevice).toHaveBeenCalledTimes(1)
    expect(onChanged).toHaveBeenCalledWith(expect.objectContaining({ device_id: 'mopeka-t1', tank_contents: 'grey_water' }))
    await waitFor(() => expect(svc.getDeviceReadings).toHaveBeenCalledTimes(2))
  })

  it('shows the device the PUT answers with once the drawer swaps it in, and whatever it hands over next', async () => {
    // The select reads the device alone: without the swap it would snap back to propane.
    const { rerender } = renderInDrawer()
    const picker = await screen.findByRole('combobox', { name: 'integrations.tankContentsFor' })

    fireEvent.change(picker, { target: { value: 'black_water' } })

    await waitFor(() => expect(svc.getDeviceReadings).toHaveBeenCalledTimes(2))
    expect(contentsPicker()).toHaveValue('black_water')

    rerender(sensor({ tank_contents: 'fresh_water' }))

    expect(contentsPicker()).toHaveValue('fresh_water')
  })

  it.each([
    ['resolves', (late: ReturnType<typeof deferred<DeviceReadingsResponse>>) => late.resolve(levelReadings(['low', 'critical']))],
    ['fails', (late: ReturnType<typeof deferred<DeviceReadingsResponse>>) => late.reject(new Error('stale'))],
  ])('keeps the lines a flip reloaded when the older load %s after it', async (_how, settleLate) => {
    // The mount's load is still out when the flip to grey water reloads. The
    // flip's answer lands first; the older one, with propane's low pair or an
    // error, must not land on top of it.
    const mount = deferred<DeviceReadingsResponse>()
    const afterFlip = deferred<DeviceReadingsResponse>()
    svc.getDeviceReadings.mockReturnValueOnce(mount.promise).mockReturnValueOnce(afterFlip.promise)
    renderInDrawer()
    fireEvent.change(await screen.findByRole('combobox', { name: 'integrations.tankContentsFor' }), {
      target: { value: 'grey_water' },
    })
    await waitFor(() => expect(svc.getDeviceReadings).toHaveBeenCalledTimes(2))

    await act(async () => afterFlip.resolve(levelReadings(['high', 'critical_high'])))
    expect(await screen.findByText('alerts for Front tank over 1')).toHaveAttribute('data-lines', 'high+critical_high')

    await act(async () => {
      settleLate(mount)
      await mount.promise.catch(() => undefined)
    })

    expect(screen.getByText('alerts for Front tank over 1')).toHaveAttribute('data-lines', 'high+critical_high')
    expect(screen.queryByText('integrations.readingsLoadError')).not.toBeInTheDocument()
    expect(screen.queryByText('integrations.sensorStatusFailed')).not.toBeInTheDocument()
  })

  it("reloads the sensor and its readings after a 409, and shows the server's contents and lines", async () => {
    // Someone flipped the tank to grey water after this block loaded: the PUT
    // answers 409, and what's on screen has to come back to the server's.
    svc.updateDevice.mockRejectedValue({
      isAxiosError: true,
      response: { status: 409, data: { detail: 'Someone else changed what this tank holds. Reload and try again.' } },
    })
    svc.getDeviceReadings
      .mockResolvedValueOnce(levelReadings(['low', 'critical']))
      .mockResolvedValueOnce(levelReadings(['high', 'critical_high']))
    const { onChanged, rerender } = renderBlock()
    // Stands in for the drawer: a change with no device reloads the list,
    // which now holds grey water.
    onChanged.mockImplementation((updated) => {
      if (!updated) rerender(sensor({ tank_contents: 'grey_water' }))
    })
    const picker = await screen.findByRole('combobox', { name: 'integrations.tankContentsFor' })
    expect(await screen.findByText('alerts for Front tank over 1')).toHaveAttribute('data-lines', 'low+critical')

    fireEvent.change(picker, { target: { value: 'fresh_water' } })

    await waitFor(() => expect(svc.getDeviceReadings).toHaveBeenCalledTimes(2))
    expect(toast.error).toHaveBeenCalled()
    expect(onChanged).toHaveBeenCalledWith()
    expect(contentsPicker()).toHaveValue('grey_water')
    await waitFor(() =>
      expect(screen.getByText('alerts for Front tank over 1')).toHaveAttribute('data-lines', 'high+critical_high'),
    )
  })

  it("stays on the server's contents when the PUT fails, and reloads nothing (guard)", async () => {
    // Guard: the select only moves when a device comes back; the test above it is its pair.
    svc.updateDevice.mockRejectedValue(new Error('boom'))
    const { onChanged } = renderBlock()
    const picker = await screen.findByRole('combobox', { name: 'integrations.tankContentsFor' })

    fireEvent.change(picker, { target: { value: 'grey_water' } })

    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(picker).toHaveValue('propane')
    expect(onChanged).not.toHaveBeenCalled()
    expect(svc.getDeviceReadings).toHaveBeenCalledTimes(1)
  })

  it('shows what the server says the tank holds', async () => {
    renderBlock(sensor({ tank_contents: 'black_water' }))

    expect(await screen.findByRole('combobox', { name: 'integrations.tankContentsFor' })).toHaveValue('black_water')
  })

  it.each([
    [true, 'local', true, ''],
    [true, 'oidc', true, ''],
    // Sign-in off: the server takes everyone as admin.
    [false, 'none', true, ''],
    // The two non-admin rows pass on main too; the three above are their pair.
    [false, 'local', false, ' (guard)'],
    [false, 'oidc', false, ' (guard)'],
  ])('offers the contents only to an admin (isAdmin=%s, auth %s: %s)%s', async (isAdmin, authMode, shown) => {
    auth.isAdmin = isAdmin
    auth.authMode = authMode
    renderBlock()
    await screen.findByText('readings for Front tank compact')

    expect(contentsPicker() !== null).toBe(shown)
    expect(screen.queryByText('integrations.tankContentsHint') !== null).toBe(shown)
  })

  it("never sends contents from a non-admin's edits (guard)", async () => {
    // Guard: passes on main, which never sends contents. Its pair is the admin table above.
    // The server answers a non-admin's tank_contents with 403, so an ordinary edit must not carry one.
    auth.isAdmin = false
    renderBlock()
    const picker = await screen.findByRole('combobox', { name: 'integrations.sourceVehicleFor' })

    fireEvent.change(picker, { target: { value: '' } })

    await waitFor(() => expect(svc.updateDevice).toHaveBeenCalled())
    expect(svc.updateDevice.mock.calls[0][1]).not.toHaveProperty('tank_contents')
    expect(contentsPicker()).toBeNull()
  })

  it('offers no contents for a preset that has none (guard)', async () => {
    // Guard: passes on main, which never offers contents. Its pair is the admin table above.
    renderBlock(sensor({ tank_contents: null }), { ...PRESET, contents: [], default_contents: null })
    await screen.findByText('readings for Front tank compact')

    expect(contentsPicker()).toBeNull()
  })
})
