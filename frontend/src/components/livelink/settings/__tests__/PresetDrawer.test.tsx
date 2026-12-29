import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import type { IntegrationTab } from '@/types/livelink'
import { toast } from 'sonner'
import { deferred } from '../../../../__tests__/deferred'

const svc = vi.hoisted(() => ({ getDevices: vi.fn(), listPresets: vi.fn() }))
vi.mock('@/services/livelinkService', () => ({ livelinkService: svc }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/vehicleService', () => ({
  vehicleService: { list: () => Promise.resolve({ vehicles: [], total: 0 }) },
}))
// A save hands up the device the PUT answered with (here renamed Grey tank);
// a removal hands nothing.
vi.mock('../SensorBlock', () => ({
  default: ({
    device,
    preset,
    onChanged,
  }: {
    device: { label: string }
    preset?: { name: string }
    onChanged: (updated?: unknown) => void
  }) => (
    <>
      <p data-preset={preset?.name}>block {device.label}</p>
      <button type="button" onClick={() => onChanged({ ...device, label: 'Grey tank' })}>
        save {device.label}
      </button>
      <button type="button" onClick={() => onChanged()}>
        remove {device.label}
      </button>
    </>
  ),
}))
vi.mock('../SensorForm', () => ({
  default: ({ onCreated }: { onCreated: (d: unknown) => void }) => (
    <button onClick={() => onCreated({ device_id: 'mopeka-t3' })}>submit-sensor</button>
  ),
}))

import PresetDrawer from '../PresetDrawer'

const TAB = { id: 'preset:mopeka', label: 'Mopeka', kind: 'generic_mqtt' } as unknown as IntegrationTab
const PRESET = { name: 'mopeka', title: 'Mopeka', description: 'Mopeka Pro Check propane tank sensors.', kind: 'generic_mqtt', readings: [] }
const device = (id: string, label: string, preset_key: string | null) => ({ device_id: id, label, preset_key, kind: 'generic_mqtt' })
const deviceList = (...devices: ReturnType<typeof device>[]) => ({ total: devices.length, online_count: 0, devices })

beforeEach(() => {
  vi.clearAllMocks()
  // Reset, not just cleared: a failing test can leave a queued answer behind.
  svc.getDevices.mockReset()
  svc.listPresets.mockResolvedValue([PRESET])
  svc.getDevices.mockResolvedValue({
    total: 3,
    online_count: 0,
    devices: [
      device('mopeka-t1', 'Front tank', 'mopeka'),
      device('mopeka-t2', 'Rear tank', 'mopeka'),
      device('shed', 'Shed sensors', null),
    ],
  })
})

describe('PresetDrawer', () => {
  it('shows one block per sensor made from this preset, and no other device', async () => {
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)

    expect(await screen.findByText('block Front tank')).toBeInTheDocument()
    expect(screen.getByText('block Rear tank')).toBeInTheDocument()
    expect(screen.queryByText('block Shed sensors')).not.toBeInTheDocument()
    expect(screen.getByText('settings:integrations.presets.mopeka.descriptionTanks')).toBeInTheDocument()
    expect(screen.queryByText(PRESET.description)).not.toBeInTheDocument()
  })

  it('hands each block its preset, which says what a tank may hold', async () => {
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)

    expect(await screen.findByText('block Front tank')).toHaveAttribute('data-preset', 'mopeka')
    expect(screen.getByText('block Rear tank')).toHaveAttribute('data-preset', 'mopeka')
  })

  it('adds a sensor from inside the drawer and refreshes the card', async () => {
    const onChanged = vi.fn()
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={onChanged} />)

    fireEvent.click(await screen.findByRole('button', { name: 'integrations.addSensor' }))
    fireEvent.click(screen.getByRole('button', { name: 'submit-sensor' }))

    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    expect(svc.getDevices).toHaveBeenCalledTimes(2)
  })

  it('lists the sensors in the order they were added', async () => {
    // The device list puts whichever reported last first; t10 after t2.
    svc.getDevices.mockResolvedValue({
      total: 3,
      online_count: 0,
      devices: [
        device('mopeka-t10', 'Spare tank', 'mopeka'),
        device('mopeka-t2', 'Rear tank', 'mopeka'),
        device('mopeka-t1', 'Front tank', 'mopeka'),
      ],
    })
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)

    await screen.findByText('block Front tank')
    expect(screen.getAllByText(/^block /).map((el) => el.textContent)).toEqual([
      'block Front tank',
      'block Rear tank',
      'block Spare tank',
    ])
  })

  it('swaps in the device a save answers with, and reloads nothing', async () => {
    const onChanged = vi.fn()
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={onChanged} />)
    await screen.findByText('block Front tank')

    fireEvent.click(screen.getByRole('button', { name: 'save Front tank' }))

    expect(await screen.findByText('block Grey tank')).toBeInTheDocument()
    expect(screen.queryByText('block Front tank')).not.toBeInTheDocument()
    expect(screen.getByText('block Rear tank')).toBeInTheDocument()
    expect(svc.getDevices).toHaveBeenCalledTimes(1)
    // The card behind the drawer still refetches its strip.
    expect(onChanged).toHaveBeenCalled()
  })

  it("reloads again when a save lands while an add's reload is out, so it keeps both", async () => {
    // The add's reload was answered before the save, so it still has the old label.
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)
    await screen.findByText('block Front tank')
    const addReload = deferred<ReturnType<typeof deviceList>>()
    const freshReload = deferred<ReturnType<typeof deviceList>>()
    svc.getDevices.mockReturnValueOnce(addReload.promise).mockReturnValueOnce(freshReload.promise)
    fireEvent.click(screen.getByRole('button', { name: 'integrations.addSensor' }))
    fireEvent.click(screen.getByRole('button', { name: 'submit-sensor' }))

    fireEvent.click(screen.getByRole('button', { name: 'save Front tank' }))
    await act(async () => {
      addReload.resolve(
        deviceList(
          device('mopeka-t1', 'Front tank', 'mopeka'),
          device('mopeka-t2', 'Rear tank', 'mopeka'),
          device('mopeka-t3', 'Spare tank', 'mopeka'),
        ),
      )
    })

    expect(screen.getByText('block Grey tank')).toBeInTheDocument()
    expect(screen.queryByText('block Front tank')).not.toBeInTheDocument()
    await act(async () => {
      freshReload.resolve(
        deviceList(
          device('mopeka-t1', 'Grey tank', 'mopeka'),
          device('mopeka-t2', 'Rear tank', 'mopeka'),
          device('mopeka-t3', 'Spare tank', 'mopeka'),
        ),
      )
    })
    expect(screen.getByText('block Grey tank')).toBeInTheDocument()
    expect(screen.getByText('block Spare tank')).toBeInTheDocument()
    expect(svc.getDevices).toHaveBeenCalledTimes(3)
  })

  it('keeps the blocks and toasts when the reload after a save fails', async () => {
    // The save already swapped its device in, so the sensors on screen are
    // right; a failed reload shouldn't take them away behind the error page.
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)
    await screen.findByText('block Front tank')
    const addReload = deferred<ReturnType<typeof deviceList>>()
    const freshReload = deferred<ReturnType<typeof deviceList>>()
    svc.getDevices.mockReturnValueOnce(addReload.promise).mockReturnValueOnce(freshReload.promise)
    fireEvent.click(screen.getByRole('button', { name: 'integrations.addSensor' }))
    fireEvent.click(screen.getByRole('button', { name: 'submit-sensor' }))

    fireEvent.click(screen.getByRole('button', { name: 'save Front tank' }))
    await act(async () => {
      freshReload.reject(new Error('boom'))
    })

    expect(toast.error).toHaveBeenCalledWith('integrations.settingsLoadError')
    expect(screen.getByText('block Grey tank')).toBeInTheDocument()
    expect(screen.getByText('block Rear tank')).toBeInTheDocument()
    expect(screen.queryByText('integrations.settingsLoadError')).not.toBeInTheDocument()
    expect(svc.getDevices).toHaveBeenCalledTimes(3)
  })

  it('says so when the sensors fail to reload after a removal, as when they fail to load', async () => {
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)
    await screen.findByText('block Front tank')
    svc.getDevices.mockRejectedValue(new Error('boom'))

    fireEvent.click(screen.getByRole('button', { name: 'remove Front tank' }))

    expect(await screen.findByText('integrations.settingsLoadError')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'common:retry' })).toBeInTheDocument()
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('ends on the newer reload when two land out of order', async () => {
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)
    await screen.findByText('block Front tank')
    const older = deferred<ReturnType<typeof deviceList>>()
    const newer = deferred<ReturnType<typeof deviceList>>()
    svc.getDevices.mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise)

    fireEvent.click(screen.getByRole('button', { name: 'remove Front tank' }))
    fireEvent.click(screen.getByRole('button', { name: 'remove Front tank' }))
    await act(async () => {
      newer.resolve(deviceList(device('mopeka-t1', 'Grey tank', 'mopeka')))
    })
    expect(screen.getByText('block Grey tank')).toBeInTheDocument()
    await act(async () => {
      older.resolve(deviceList(device('mopeka-t1', 'Front tank', 'mopeka')))
    })

    expect(screen.getByText('block Grey tank')).toBeInTheDocument()
    expect(screen.queryByText('block Front tank')).not.toBeInTheDocument()
  })

  it("doesn't let an older reload's failure cover a newer one's sensors", async () => {
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)
    await screen.findByText('block Front tank')
    const older = deferred<ReturnType<typeof deviceList>>()
    const newer = deferred<ReturnType<typeof deviceList>>()
    svc.getDevices.mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise)

    fireEvent.click(screen.getByRole('button', { name: 'remove Front tank' }))
    fireEvent.click(screen.getByRole('button', { name: 'remove Front tank' }))
    await act(async () => {
      newer.resolve(deviceList(device('mopeka-t1', 'Grey tank', 'mopeka')))
    })
    await act(async () => {
      older.reject(new Error('boom'))
    })

    expect(screen.getByText('block Grey tank')).toBeInTheDocument()
    expect(screen.queryByText('integrations.settingsLoadError')).not.toBeInTheDocument()
  })

  it('says so when there are no sensors yet', async () => {
    svc.getDevices.mockResolvedValue({ total: 0, online_count: 0, devices: [] })
    render(<PresetDrawer open tab={TAB} onClose={vi.fn()} onChanged={vi.fn()} />)

    expect(await screen.findByText('integrations.noSensors')).toBeInTheDocument()
  })

  it("falls back to the server's description for a preset it has no words for", async () => {
    // Regression guard: every preset read this way before the table existed.
    svc.listPresets.mockResolvedValue([{ ...PRESET, name: 'victron', description: 'Victron shunts.' }])
    svc.getDevices.mockResolvedValue({ total: 0, online_count: 0, devices: [] })
    const tab = { ...TAB, id: 'preset:victron', label: 'Victron' } as unknown as IntegrationTab
    render(<PresetDrawer open tab={tab} onClose={vi.fn()} onChanged={vi.fn()} />)

    expect(await screen.findByText('Victron shunts.')).toBeInTheDocument()
  })
})
