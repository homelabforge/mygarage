import { describe, it, expect, vi, afterEach } from 'vitest'
import { controllerKeepsNoAccountData } from '../swCapability'

// #332: the page asks the worker in charge whether it keeps account data. An
// older worker never answers, and then signing someone else in has to clear
// what it kept first.

interface FakeController {
  postMessage: (message: unknown, transfer: MessagePort[]) => void
  asked: unknown[]
}

function controller(answer?: unknown): FakeController {
  const fake: FakeController = {
    asked: [],
    postMessage: (message, transfer) => {
      fake.asked.push(message)
      const port = transfer[0]
      if (answer !== undefined) port.postMessage(answer)
      port.close()
    },
  }
  return fake
}

function controlledBy(worker: unknown, active: unknown = null): void {
  Object.defineProperty(navigator, 'serviceWorker', {
    value: { controller: worker, getRegistration: (): Promise<unknown> => Promise.resolve(active ? { active } : undefined) },
    configurable: true,
  })
}

afterEach(() => {
  vi.useRealTimers()
  Reflect.deleteProperty(navigator, 'serviceWorker')
})

describe('controllerKeepsNoAccountData', () => {
  it('says yes with no worker at all', async () => {
    await expect(controllerKeepsNoAccountData()).resolves.toBe(true)
  })

  it('says yes with no worker registered at all', async () => {
    controlledBy(null)
    await expect(controllerKeepsNoAccountData()).resolves.toBe(true)
  })

  // Security review + Fable F-6: a hard reload leaves the page uncontrolled,
  // but an older worker can still be serving the app's other tabs.
  it("asks the active worker when this page has none in charge, and says no when it's silent", async () => {
    vi.useFakeTimers()
    const active = controller()
    controlledBy(null, active)

    const answer = controllerKeepsNoAccountData()
    await vi.advanceTimersByTimeAsync(1_000)
    // red (76355656): no controller read as yes, without asking anyone.
    await expect(answer).resolves.toBe(false)
    expect(active.asked).toEqual([{ type: 'MYGARAGE_CAPABILITIES' }])
  })

  it('believes the active worker when it says it keeps nothing', async () => {
    const active = controller({ accountData: false })
    controlledBy(null, active)
    await expect(controllerKeepsNoAccountData()).resolves.toBe(true)
  })

  it('says no when getRegistration itself fails', async () => {
    Object.defineProperty(navigator, 'serviceWorker', {
      value: { controller: null, getRegistration: (): Promise<never> => Promise.reject(new Error('blocked')) },
      configurable: true,
    })
    await expect(controllerKeepsNoAccountData()).resolves.toBe(false)
  })

  // Codex confirm R1-H3 / Fable C-2: the one wait on the sign-in path with no bound.
  it("says no when getRegistration doesn't answer within a second", async () => {
    vi.useFakeTimers()
    Object.defineProperty(navigator, 'serviceWorker', {
      value: { controller: null, getRegistration: (): Promise<never> => new Promise(() => {}) },
      configurable: true,
    })

    const answer = controllerKeepsNoAccountData()
    await vi.advanceTimersByTimeAsync(1_000)
    // red (3d73705f): it waited for good.
    await expect(answer).resolves.toBe(false)
  })

  // Codex R1-M2: the yes was the old worker's, so it says nothing about the new one.
  it('says no when another worker takes over while the answer is on its way', async () => {
    const legacy = controller()
    const current: FakeController = {
      asked: [],
      postMessage: (message, transfer) => {
        current.asked.push(message)
        // An older worker takes control before the page reads this yes.
        controlledBy(legacy)
        transfer[0].postMessage({ accountData: false })
        transfer[0].close()
      },
    }
    controlledBy(current)

    // red (76355656)
    await expect(controllerKeepsNoAccountData()).resolves.toBe(false)
    expect(legacy.asked).toEqual([])
  })

  it('asks the worker in charge, and believes it', async () => {
    const worker = controller({ accountData: false })
    controlledBy(worker)

    await expect(controllerKeepsNoAccountData()).resolves.toBe(true)
    expect(worker.asked).toEqual([{ type: 'MYGARAGE_CAPABILITIES' }])
  })

  it("asks a worker it's already heard from no more", async () => {
    const worker = controller({ accountData: false })
    controlledBy(worker)
    await controllerKeepsNoAccountData()
    await controllerKeepsNoAccountData()

    expect(worker.asked).toHaveLength(1)
  })

  it('asks a new worker afresh', async () => {
    const first = controller({ accountData: false })
    controlledBy(first)
    await controllerKeepsNoAccountData()
    const second = controller({ accountData: false })
    controlledBy(second)
    await controllerKeepsNoAccountData()

    expect(second.asked).toHaveLength(1)
  })

  it("says no after a second's silence, and asks again next time", async () => {
    vi.useFakeTimers()
    const worker = controller()
    controlledBy(worker)

    const first = controllerKeepsNoAccountData()
    await vi.advanceTimersByTimeAsync(1_000)
    await expect(first).resolves.toBe(false)
    const second = controllerKeepsNoAccountData()
    await vi.advanceTimersByTimeAsync(1_000)
    await expect(second).resolves.toBe(false)

    // A slow-starting new worker gets another chance (Fable F-5).
    expect(worker.asked).toHaveLength(2)
  })

  it('says no to a worker that says it keeps account data', async () => {
    controlledBy(controller({ accountData: true }))
    await expect(controllerKeepsNoAccountData()).resolves.toBe(false)
  })

  it("says no when the message can't be sent", async () => {
    controlledBy({
      postMessage: (): void => {
        throw new Error('detached')
      },
    })
    await expect(controllerKeepsNoAccountData()).resolves.toBe(false)
  })
})
