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

function controlledBy(worker: unknown): void {
  Object.defineProperty(navigator, 'serviceWorker', { value: { controller: worker }, configurable: true })
}

afterEach(() => {
  vi.useRealTimers()
  Reflect.deleteProperty(navigator, 'serviceWorker')
})

describe('controllerKeepsNoAccountData', () => {
  it('says yes with no worker at all', async () => {
    await expect(controllerKeepsNoAccountData()).resolves.toBe(true)
  })

  it('says yes with nothing in charge of this page', async () => {
    controlledBy(null)
    await expect(controllerKeepsNoAccountData()).resolves.toBe(true)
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
