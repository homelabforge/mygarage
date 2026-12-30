import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { PresetInfo } from '@/types/livelinkTopicMap'

const discoverTopics = vi.fn()
const applyPreset = vi.fn()
vi.mock('@/services/livelinkService', () => ({
  livelinkService: {
    discoverTopics: (prefix: string, seconds: number) => discoverTopics(prefix, seconds),
    applyPreset: (name: string, body: unknown) => applyPreset(name, body),
  },
}))

import SensorForm from '../SensorForm'

const r = (suffix: string, name: string, def: string, keywords: string[], required = false) => ({
  suffix,
  name,
  unit: null,
  default_topic: def,
  keywords,
  required,
})

const PRESET: PresetInfo = {
  name: 'mopeka',
  title: 'Mopeka',
  description: 'Mopeka Pro Check propane tank sensors.',
  kind: 'generic_mqtt',
  readings: [
    r('LEVEL_PCT', 'level', 'level_percent', ['level'], true),
    r('TEMP_C', 'temperature', 'temperature_c', ['temp']),
    r('SENSOR_BATT_PCT', 'battery', 'battery_percent', ['batt']),
  ],
}
/** The same preset once it says what its tanks may hold. */
const TANKS: PresetInfo = {
  ...PRESET,
  contents: ['propane', 'fresh_water', 'grey_water', 'black_water'],
  default_contents: 'propane',
}
const VEHICLE = { vin: '4EZFD3821P6080615', nickname: 'Durango', year: 2023, make: 'KZ', model: 'Durango' }
const LEVEL = 'mygarage/rv/propane/tank1/level_percent'
// Mopeka's reading labels are looked up by suffix; the mock hands keys back.
const TEMPERATURE = 'settings:integrations.presets.mopeka.readings.TEMP_C'
const BATTERY = 'settings:integrations.presets.mopeka.readings.SENSOR_BATT_PCT'
const HEARD_TEMPERATURE = 'mygarage/rv/propane/tank1/temperature_c'
const HEARD_BATTERY = 'mygarage/rv/propane/tank1/battery_percent'
/** A listen that heard the level and both other readings. */
const HEARD = [
  { topic: LEVEL, sample: '71' },
  { topic: HEARD_TEMPERATURE, sample: '36' },
  { topic: HEARD_BATTERY, sample: '88' },
]
/** A gateway with names of its own, so what's heard can't pass for a reference guess. */
const GATEWAY_TEMPERATURE = 'mygarage/rv/propane/tank1/temp'
const GATEWAY_BATTERY = 'mygarage/rv/propane/tank1/batt'
const GATEWAY_HEARD = [
  { topic: LEVEL, sample: '71' },
  { topic: GATEWAY_TEMPERATURE, sample: '36' },
  { topic: GATEWAY_BATTERY, sample: '88' },
]
/** The level with a typo in its folder, as pasted before it's corrected. */
const TYPO = 'mygarage/rv/propane/tnak1/level_percent'

/** What axios rejects with when its timeout runs out: no response at all. */
const timeoutError = (): Error =>
  Object.assign(new Error('timeout of 25000ms exceeded'), { isAxiosError: true, code: 'ECONNABORTED' })

/** What axios rejects with, as far as getActionErrorMessage reads it. */
const httpError = (status: number, detail: string): Error =>
  Object.assign(new Error(`Request failed with status code ${status}`), {
    isAxiosError: true,
    response: { status, data: { detail } },
  })

const renderForm = () => {
  const onCreated = vi.fn()
  render(<SensorForm preset={PRESET} vehicles={[VEHICLE as never]} onCreated={onCreated} />)
  return { onCreated }
}

const enterLevel = (value = LEVEL): void => {
  const field = screen.getByLabelText('integrations.levelTopic *')
  fireEvent.change(field, { target: { value } })
  fireEvent.blur(field)
}

beforeEach(() => {
  vi.clearAllMocks()
  discoverTopics.mockResolvedValue([])
  applyPreset.mockResolvedValue({ device_id: 'mopeka-t1' })
})

describe('SensorForm', () => {
  it("labels Mopeka's readings in the reader's language, not the server's English", () => {
    renderForm()

    expect(screen.queryByLabelText('Temperature')).not.toBeInTheDocument()
    expect(screen.getByLabelText(TEMPERATURE)).toBeInTheDocument()
    expect(screen.getByLabelText(BATTERY)).toBeInTheDocument()
  })

  it("falls back to the server's reading name for a preset it has no words for", () => {
    // Regression guard: every preset read this way before the table existed.
    render(<SensorForm preset={{ ...PRESET, name: 'victron' }} vehicles={[]} onCreated={vi.fn()} />)

    expect(screen.getByLabelText('Temperature')).toBeInTheDocument()
    expect(screen.getByLabelText('Battery')).toBeInTheDocument()
  })

  it('needs a name and a level topic before it can add', async () => {
    renderForm()
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })
    expect(add).toBeDisabled()

    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    expect(add).toBeDisabled()
    enterLevel()

    await waitFor(() => expect(add).toBeEnabled())
  })

  it("listens under the level topic's shape and fills what it hears", async () => {
    discoverTopics.mockResolvedValue([
      { topic: LEVEL, sample: '71' },
      { topic: 'mygarage/rv/propane/tank1/temperature_c', sample: '36' },
    ])
    renderForm()

    enterLevel()

    await waitFor(() => expect(discoverTopics).toHaveBeenCalledWith('mygarage/rv/propane/tank1/#', 5))
    expect(await screen.findByDisplayValue('mygarage/rv/propane/tank1/temperature_c')).toBeInTheDocument()
    // Battery was not heard, so it is left empty rather than guessed.
    expect(screen.getByLabelText(BATTERY)).toHaveValue('')
  })

  it('falls back to the reference names when discovery fails', async () => {
    discoverTopics.mockRejectedValue(new Error('no broker'))
    renderForm()

    enterLevel()

    expect(await screen.findByDisplayValue('mygarage/rv/propane/tank1/battery_percent')).toBeInTheDocument()
  })

  it('never overwrites a field the operator typed in', async () => {
    let finish: (v: unknown) => void = () => {}
    discoverTopics.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    renderForm()

    enterLevel()
    // Typed DURING the listen, which a captured copy of the edits would miss.
    fireEvent.change(screen.getByLabelText(TEMPERATURE), { target: { value: 'my/own/temp' } })
    finish([{ topic: 'mygarage/rv/propane/tank1/temperature_c', sample: '36' }])

    await waitFor(() => expect(discoverTopics).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByLabelText(TEMPERATURE)).toHaveValue('my/own/temp'))
  })

  it('sends only the readings that have a topic, with the vehicle', async () => {
    discoverTopics.mockResolvedValue([
      { topic: LEVEL, sample: '71' },
      { topic: 'mygarage/rv/propane/tank1/temperature_c', sample: '36' },
    ])
    const { onCreated } = renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: ' Front tank ' } })
    fireEvent.change(screen.getByLabelText('integrations.sourceVehicle'), { target: { value: VEHICLE.vin } })
    enterLevel()
    await screen.findByDisplayValue('mygarage/rv/propane/tank1/temperature_c')

    fireEvent.click(screen.getByRole('button', { name: 'integrations.addSensor' }))

    await waitFor(() =>
      expect(applyPreset).toHaveBeenCalledWith('mopeka', {
        label: 'Front tank',
        vin: VEHICLE.vin,
        topics: { LEVEL_PCT: LEVEL, TEMP_C: 'mygarage/rv/propane/tank1/temperature_c' },
      }),
    )
    expect(onCreated).toHaveBeenCalledWith({ device_id: 'mopeka-t1' })
  })

  it("shows the server's reason when a topic is already taken", async () => {
    applyPreset.mockRejectedValue(httpError(409, 'Topic x is already mapped by device rvgateway'))
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    enterLevel()
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })
    await waitFor(() => expect(add).toBeEnabled())

    fireEvent.click(add)

    expect(await screen.findByRole('alert')).toHaveTextContent('already mapped by device rvgateway')
  })

  it('waits for the listen before it adds', async () => {
    // Tapping Add is what blurs the level field, so the listen starts on the
    // way to the click. That tap used to save the level and nothing else.
    let finish: (v: unknown) => void = () => {}
    discoverTopics.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })

    enterLevel()
    fireEvent.click(add)

    expect(applyPreset).not.toHaveBeenCalled()
    expect(add).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('integrations.listeningForReadings')

    finish(HEARD)
    await screen.findByDisplayValue(HEARD_TEMPERATURE)
    await waitFor(() => expect(add).toBeEnabled())
    fireEvent.click(add)

    await waitFor(() =>
      expect(applyPreset).toHaveBeenCalledWith('mopeka', {
        label: 'Front tank',
        vin: null,
        topics: { LEVEL_PCT: LEVEL, TEMP_C: HEARD_TEMPERATURE, SENSOR_BATT_PCT: HEARD_BATTERY },
      }),
    )
    expect(applyPreset).toHaveBeenCalledTimes(1)
  })

  it('refuses a click that lands before the blur has rendered', () => {
    // In a browser the blur renders in a microtask, before the click arrives, so
    // the tap meets a disabled button. One act() holds that render back, so the
    // click runs submit() on the old closure and only its own guard stops it.
    discoverTopics.mockReturnValue(new Promise(() => {}))
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    const field = screen.getByLabelText('integrations.levelTopic *')
    fireEvent.change(field, { target: { value: LEVEL } })
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })
    expect(add).toBeEnabled()

    act(() => {
      fireEvent.blur(field)
      fireEvent.click(add)
    })

    expect(discoverTopics).toHaveBeenCalledTimes(1)
    expect(applyPreset).not.toHaveBeenCalled()
    expect(add).toBeDisabled()
  })

  it('starts the listen, rather than adding, on a click that never left the level field', async () => {
    // A screen reader's or a script's click doesn't move focus, so no blur
    // ever started the listen.
    let finish: (v: unknown) => void = () => {}
    discoverTopics.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    fireEvent.change(screen.getByLabelText('integrations.levelTopic *'), { target: { value: LEVEL } })
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })

    fireEvent.click(add)

    expect(applyPreset).not.toHaveBeenCalled()
    expect(discoverTopics).toHaveBeenCalledWith('mygarage/rv/propane/tank1/#', 5)
    expect(add).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('integrations.listeningForReadings')

    finish(HEARD)
    await screen.findByDisplayValue(HEARD_TEMPERATURE)
    await waitFor(() => expect(add).toBeEnabled())
    fireEvent.click(add)

    await waitFor(() =>
      expect(applyPreset).toHaveBeenCalledWith('mopeka', expect.objectContaining({
        topics: { LEVEL_PCT: LEVEL, TEMP_C: HEARD_TEMPERATURE, SENSOR_BATT_PCT: HEARD_BATTERY },
      })),
    )
    expect(discoverTopics).toHaveBeenCalledTimes(1)
  })

  it('keeps Add off while a newer listen runs, even once the older one answers', async () => {
    let finishFirst: (v: unknown) => void = () => {}
    let finishSecond: (v: unknown) => void = () => {}
    discoverTopics
      .mockReturnValueOnce(new Promise((resolve) => (finishFirst = resolve)))
      .mockReturnValueOnce(new Promise((resolve) => (finishSecond = resolve)))
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })
    enterLevel(TYPO)
    enterLevel()

    await act(async () => finishFirst([]))

    // The typo's answer is dropped, and so is its say over the gate.
    expect(add).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('integrations.listeningForReadings')

    await act(async () => finishSecond(GATEWAY_HEARD))
    expect(add).toBeEnabled()
    expect(screen.getByLabelText(TEMPERATURE)).toHaveValue(GATEWAY_TEMPERATURE)
  })

  it('keeps the level a newer listen heard when an older one fails late', async () => {
    // The typo's listen times out after the corrected one answered. Forgetting
    // the level then would make Add listen again for a topic it already heard.
    let failTypo: (e: unknown) => void = () => {}
    discoverTopics
      .mockReturnValueOnce(new Promise((_resolve, reject) => (failTypo = reject)))
      .mockResolvedValueOnce(GATEWAY_HEARD)
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    enterLevel(TYPO)
    enterLevel()
    await screen.findByDisplayValue(GATEWAY_TEMPERATURE)

    await act(async () => failTypo(timeoutError()))
    fireEvent.click(screen.getByRole('button', { name: 'integrations.addSensor' }))

    await waitFor(() =>
      expect(applyPreset).toHaveBeenCalledWith('mopeka', {
        label: 'Front tank',
        vin: null,
        topics: { LEVEL_PCT: LEVEL, TEMP_C: GATEWAY_TEMPERATURE, SENSOR_BATT_PCT: GATEWAY_BATTERY },
      }),
    )
    expect(discoverTopics).toHaveBeenCalledTimes(2)
  })

  it('listens again only when the level topic changed', async () => {
    renderForm()
    const field = screen.getByLabelText('integrations.levelTopic *')

    enterLevel()
    fireEvent.blur(field)
    await waitFor(() => expect(discoverTopics).toHaveBeenCalledTimes(1))
    enterLevel('mygarage/rv/propane/tank2/level_percent')

    await waitFor(() => expect(discoverTopics).toHaveBeenCalledTimes(2))
    expect(discoverTopics).toHaveBeenLastCalledWith('mygarage/rv/propane/tank2/#', 5)
  })

  it('drops a late answer for a level topic since changed', async () => {
    let finishFirst: (v: unknown) => void = () => {}
    discoverTopics
      .mockReturnValueOnce(new Promise((resolve) => (finishFirst = resolve)))
      .mockResolvedValueOnce([
        { topic: 'mygarage/rv/propane/tank2/level_percent', sample: '40' },
        { topic: 'mygarage/rv/propane/tank2/temperature_c', sample: '30' },
      ])
    renderForm()

    enterLevel()
    enterLevel('mygarage/rv/propane/tank2/level_percent')
    await screen.findByDisplayValue('mygarage/rv/propane/tank2/temperature_c')
    finishFirst([{ topic: 'mygarage/rv/propane/tank1/temperature_c', sample: '36' }])

    await waitFor(() => expect(discoverTopics).toHaveBeenCalledTimes(2))
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.getByLabelText(TEMPERATURE)).toHaveValue('mygarage/rv/propane/tank2/temperature_c')
  })

  it('refuses one topic for two readings', async () => {
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    enterLevel()
    await waitFor(() => expect(discoverTopics).toHaveBeenCalled())

    fireEvent.change(screen.getByLabelText(TEMPERATURE), { target: { value: 'my/topic' } })
    fireEvent.change(screen.getByLabelText(BATTERY), { target: { value: 'my/topic' } })

    expect(await screen.findByText('integrations.readingTopicsRepeat')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'integrations.addSensor' })).toBeDisabled()
  })

  it('refuses a wildcard topic', async () => {
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })

    enterLevel('mygarage/rv/propane/+/level_percent')

    expect(await screen.findByText('integrations.mqttErrorsTopicMustBeExact')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'integrations.addSensor' })).toBeDisabled()
  })

  it('asks what the tank holds, starting at the preset default, and sends the pick as contents', async () => {
    render(<SensorForm preset={TANKS} vehicles={[]} onCreated={vi.fn()} />)
    const contents = screen.getByLabelText('integrations.tankContents')

    expect(contents).toHaveValue('propane')
    expect(Array.from((contents as HTMLSelectElement).options).map((o) => o.text)).toEqual([
      'settings:integrations.tankContentsNames.propane',
      'settings:integrations.tankContentsNames.fresh_water',
      'settings:integrations.tankContentsNames.grey_water',
      'settings:integrations.tankContentsNames.black_water',
    ])
    fireEvent.change(contents, { target: { value: 'black_water' } })
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Black tank' } })
    enterLevel('mygarage/rv/waste/black/level_percent')
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })
    await waitFor(() => expect(add).toBeEnabled())

    fireEvent.click(add)

    await waitFor(() =>
      expect(applyPreset).toHaveBeenCalledWith('mopeka', {
        label: 'Black tank',
        vin: null,
        // Nothing heard, so the reference names are suggested.
        topics: {
          LEVEL_PCT: 'mygarage/rv/waste/black/level_percent',
          TEMP_C: 'mygarage/rv/waste/black/temperature_c',
          SENSOR_BATT_PCT: 'mygarage/rv/waste/black/battery_percent',
        },
        contents: 'black_water',
      }),
    )
  })

  it('sends the default contents when left alone', async () => {
    render(<SensorForm preset={{ ...TANKS, default_contents: 'fresh_water' }} vehicles={[]} onCreated={vi.fn()} />)
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Fresh tank' } })
    enterLevel()
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })
    await waitFor(() => expect(add).toBeEnabled())

    fireEvent.click(add)

    await waitFor(() => expect(applyPreset).toHaveBeenCalledWith('mopeka', expect.objectContaining({ contents: 'fresh_water' })))
  })

  it('asks nothing about contents for a preset with none, and sends none (guard)', async () => {
    // Guard: passes on main. Its pair is the test above, which fails there.
    renderForm()
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
    enterLevel()
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })
    await waitFor(() => expect(add).toBeEnabled())

    expect(screen.queryByLabelText('integrations.tankContents')).not.toBeInTheDocument()
    fireEvent.click(add)

    await waitFor(() => expect(applyPreset).toHaveBeenCalled())
    expect(applyPreset.mock.calls[0][1]).not.toHaveProperty('contents')
  })
})


describe('SensorForm, when the server is already listening', () => {
  // The server listens once at a time and 409s the rest. The form waits
  // LISTEN_SECONDS plus a second, then asks again.
  const BUSY_WAIT = 6_000
  const busy = (): Error => httpError(409, 'A discovery run is already in progress')
  /** Lets an answer or a refusal land. */
  const settle = (): Promise<void> =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
  const waitOut = (): Promise<void> =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(BUSY_WAIT)
      await vi.advanceTimersByTimeAsync(0)
    })
  const nameIt = (): void => {
    fireEvent.change(screen.getByLabelText('integrations.sensorName *'), { target: { value: 'Front tank' } })
  }

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('waits out a listen the server is still running, then saves what it really heard', async () => {
    // Fable's repro: a typo'd level corrected inside the first listen's 5 s got
    // a 409, which read as "heard nothing", so Add saved the reference guesses.
    let finishTypo: (v: unknown) => void = () => {}
    discoverTopics
      .mockReturnValueOnce(new Promise((resolve) => (finishTypo = resolve)))
      .mockRejectedValueOnce(busy())
      .mockResolvedValueOnce(GATEWAY_HEARD)
    renderForm()
    nameIt()
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })

    enterLevel(TYPO)
    enterLevel()
    await settle()
    fireEvent.click(add)

    expect(applyPreset).not.toHaveBeenCalled()
    expect(add).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('integrations.listeningForReadings')

    await act(async () => finishTypo([]))
    expect(add).toBeDisabled()

    await waitOut()

    expect(discoverTopics).toHaveBeenCalledTimes(3)
    expect(discoverTopics).toHaveBeenLastCalledWith('mygarage/rv/propane/tank1/#', 5)
    expect(screen.getByLabelText(TEMPERATURE)).toHaveValue(GATEWAY_TEMPERATURE)
    fireEvent.click(add)
    expect(applyPreset).toHaveBeenCalledWith('mopeka', {
      label: 'Front tank',
      vin: null,
      topics: { LEVEL_PCT: LEVEL, TEMP_C: GATEWAY_TEMPERATURE, SENSOR_BATT_PCT: GATEWAY_BATTERY },
    })
    await settle()
  })

  it('asks twice more at most, then guesses, and the next blur listens again', async () => {
    discoverTopics.mockRejectedValue(busy())
    renderForm()
    nameIt()
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })

    enterLevel()
    await settle()
    await waitOut()
    expect(add).toBeDisabled()
    await waitOut()

    expect(discoverTopics).toHaveBeenCalledTimes(3)
    expect(screen.getByLabelText(TEMPERATURE)).toHaveValue(HEARD_TEMPERATURE)
    expect(add).toBeEnabled()
    await waitOut()
    expect(discoverTopics).toHaveBeenCalledTimes(3)

    // It gave up, so the same level doesn't count as heard.
    fireEvent.blur(screen.getByLabelText('integrations.levelTopic *'))
    expect(discoverTopics).toHaveBeenCalledTimes(4)
  })

  it('drops a waiting retry once a newer listen has started', async () => {
    discoverTopics.mockRejectedValueOnce(busy()).mockResolvedValueOnce(GATEWAY_HEARD)
    renderForm()

    enterLevel(TYPO)
    await settle()
    enterLevel()
    await settle()
    expect(screen.getByLabelText(TEMPERATURE)).toHaveValue(GATEWAY_TEMPERATURE)

    await waitOut()

    // The typo's retry never asked, so it can't take the server's one listen.
    expect(discoverTopics).toHaveBeenCalledTimes(2)
    expect(screen.getByLabelText(TEMPERATURE)).toHaveValue(GATEWAY_TEMPERATURE)
  })

  it('drops a waiting retry when the form closes', async () => {
    discoverTopics.mockRejectedValueOnce(busy())
    const { unmount } = render(<SensorForm preset={PRESET} vehicles={[]} onCreated={vi.fn()} />)

    enterLevel()
    await settle()
    unmount()
    await waitOut()

    expect(discoverTopics).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['MQTT that is off (503)', () => httpError(503, 'MQTT is off; turn it on in the Mosquitto settings')],
    ['a broker that refuses (502)', () => httpError(502, 'MQTT broker: [code:5] Connection refused')],
  ])('guesses at once for %s, and the first Add saves the guesses', async (_what, failure) => {
    // Asking again won't fix either, so there's no retry and no second listen
    // on Add: the tap would just be swallowed.
    discoverTopics.mockRejectedValue(failure())
    renderForm()
    nameIt()
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })

    enterLevel()
    await settle()

    expect(screen.getByLabelText(TEMPERATURE)).toHaveValue(HEARD_TEMPERATURE)
    expect(add).toBeEnabled()
    await waitOut()
    expect(discoverTopics).toHaveBeenCalledTimes(1)

    fireEvent.click(add)
    expect(applyPreset).toHaveBeenCalledWith('mopeka', {
      label: 'Front tank',
      vin: null,
      topics: { LEVEL_PCT: LEVEL, TEMP_C: HEARD_TEMPERATURE, SENSOR_BATT_PCT: HEARD_BATTERY },
    })
    expect(discoverTopics).toHaveBeenCalledTimes(1)
    await settle()
  })

  it("doesn't retry a request that timed out, and Add listens once more before it saves the guesses", async () => {
    // No answer at all can clear, unlike a 503 or 502, so Add gets one more listen.
    discoverTopics.mockRejectedValue(timeoutError())
    renderForm()
    nameIt()
    const add = screen.getByRole('button', { name: 'integrations.addSensor' })

    enterLevel()
    await settle()

    // Guessed straight away: only a 409 is worth waiting out.
    expect(screen.getByLabelText(TEMPERATURE)).toHaveValue(HEARD_TEMPERATURE)
    expect(add).toBeEnabled()

    // A guess isn't something heard, so Add listens first.
    fireEvent.click(add)
    expect(discoverTopics).toHaveBeenCalledTimes(2)
    expect(applyPreset).not.toHaveBeenCalled()
    await settle()

    // That failed too. Add's own try isn't forgotten, so this one saves.
    fireEvent.click(add)
    expect(applyPreset).toHaveBeenCalledWith('mopeka', {
      label: 'Front tank',
      vin: null,
      topics: { LEVEL_PCT: LEVEL, TEMP_C: HEARD_TEMPERATURE, SENSOR_BATT_PCT: HEARD_BATTERY },
    })
    expect(discoverTopics).toHaveBeenCalledTimes(2)
    await settle()
  })
})
