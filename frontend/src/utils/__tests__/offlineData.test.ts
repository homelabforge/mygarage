import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { claimOfflineData, forgetOfflineData } from '../offlineData'

const COPIES = [
  'analytics-cache-1-V1',
  'garage-analytics-cache',
  'vehicle-cache-V1',
  'photos-cache-V1',
]
const PREFS = ['theme', 'accent', 'unit_preference']
const MARKER = 'offline-data-owner'

interface FakeRequest {
  url: string
}

// Just enough CacheStorage for forgetOfflineData: named caches holding requests.
class FakeCache {
  entries: FakeRequest[]
  constructor(urls: string[]) {
    this.entries = urls.map((url) => ({ url }))
  }
  keys(): Promise<FakeRequest[]> {
    return Promise.resolve([...this.entries])
  }
  delete(request: FakeRequest): Promise<boolean> {
    const before = this.entries.length
    this.entries = this.entries.filter((entry) => entry.url !== request.url)
    return Promise.resolve(this.entries.length !== before)
  }
  urls(): string[] {
    return this.entries.map((entry) => entry.url)
  }
}

const ORIGIN = 'http://localhost:3000'

function fakeCaches(): { storage: unknown; byName: Map<string, FakeCache> } {
  const byName = new Map<string, FakeCache>([
    ['mygarage-static-x', new FakeCache([`${ORIGIN}/api/vehicles`, `${ORIGIN}/assets/a.js`])],
    ['mygarage-runtime-x', new FakeCache([`${ORIGIN}/api/vehicles`, `${ORIGIN}/assets/a.js`])],
  ])
  const storage = {
    keys: (): Promise<string[]> => Promise.resolve([...byName.keys()]),
    open: (name: string): Promise<FakeCache> => Promise.resolve(byName.get(name)!),
  }
  return { storage, byName }
}

function seed(): void {
  for (const key of [...COPIES, ...PREFS]) localStorage.setItem(key, '{}')
}

let byName: Map<string, FakeCache>

beforeEach(() => {
  localStorage.clear()
  seed()
  const fake = fakeCaches()
  byName = fake.byName
  vi.stubGlobal('caches', fake.storage)
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('forgetOfflineData', () => {
  it('drops every offline copy and keeps the preferences', async () => {
    await forgetOfflineData()

    // Pins out a forget that only knows analytics-cache- (the old forgetAllAnalytics).
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    for (const key of PREFS) expect(localStorage.getItem(key)).toBe('{}')
  })

  it('deletes only the runtime cache API entries', async () => {
    await forgetOfflineData()

    // Pins out a forget that leaves the service worker alone, or one that
    // empties whole caches including the static shell.
    expect(byName.get('mygarage-runtime-x')!.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`])
    expect(byName.get('mygarage-static-x')!.urls()).toStrictEqual([
      `${ORIGIN}/api/vehicles`,
      `${ORIGIN}/assets/a.js`,
    ])
  })

  it('clears localStorage before its first await', async () => {
    // Hold the CacheStorage pass open so the promise can't resolve yet.
    let release = (): void => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    vi.stubGlobal('caches', {
      keys: async (): Promise<string[]> => {
        await gate
        return []
      },
      open: (): Promise<never> => Promise.reject(new Error('unused')),
    })

    const done = forgetOfflineData()
    // Pins out a forget that awaits the caches first: a tab closed mid-logout
    // would keep the copies.
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    release()
    await done
  })

  it('resolves with no CacheStorage at all', async () => {
    vi.stubGlobal('caches', undefined)
    await expect(forgetOfflineData()).resolves.toBe(true)
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
  })

  // Codex R2-M3: a logout sweep that ran late deleted the next account's
  // fresh responses. Once someone's claimed the copies they're theirs.
  it('stops deleting once someone claims the copies, when asked to', async () => {
    let answerKeys: () => void = () => {}
    const runtime = byName.get('mygarage-runtime-x')!
    vi.stubGlobal('caches', {
      keys: (): Promise<string[]> => new Promise((resolve) => (answerKeys = () => resolve(['mygarage-runtime-x']))),
      open: (): Promise<FakeCache> => Promise.resolve(runtime),
    })
    const sweep = forgetOfflineData({ untilClaimed: true })
    localStorage.setItem(MARKER, '2')
    answerKeys()
    await sweep

    expect(runtime.urls()).toContain(`${ORIGIN}/api/vehicles`)
  })

  it('deletes even after a claim when not asked to stop', async () => {
    let answerKeys: () => void = () => {}
    const runtime = byName.get('mygarage-runtime-x')!
    vi.stubGlobal('caches', {
      keys: (): Promise<string[]> => new Promise((resolve) => (answerKeys = () => resolve(['mygarage-runtime-x']))),
      open: (): Promise<FakeCache> => Promise.resolve(runtime),
    })
    const sweep = forgetOfflineData()
    localStorage.setItem(MARKER, '2')
    answerKeys()
    await sweep

    // Pins out a stop that's on for every caller: a claim's own sweep must
    // still take the last account's responses.
    expect(runtime.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`])
  })

  it('still clears the service worker cache when localStorage throws', async () => {
    vi.spyOn(Storage.prototype, 'key').mockImplementation(() => {
      throw new Error('blocked')
    })

    // Pins out a single try around both passes, where a storage failure skips the caches.
    await expect(forgetOfflineData()).resolves.toBe(true)
    expect(byName.get('mygarage-runtime-x')!.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`])
  })
})

describe('claimOfflineData', () => {
  it('keeps the data for the same owner', async () => {
    localStorage.setItem(MARKER, '1')
    await claimOfflineData('1')

    // Pins out a claim that wipes on every load.
    expect(localStorage.getItem('vehicle-cache-V1')).toBe('{}')
    expect(byName.get('mygarage-runtime-x')!.urls()).toHaveLength(2)
    expect(localStorage.getItem(MARKER)).toBe('1')
  })

  it('wipes the data for a different owner', async () => {
    localStorage.setItem(MARKER, '1')
    await expect(claimOfflineData('2')).resolves.toBe(true)

    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    expect(byName.get('mygarage-runtime-x')!.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`])
    expect(localStorage.getItem(MARKER)).toBe('2')
  })

  it('wipes data an older build left with no marker', async () => {
    await claimOfflineData('1')

    // Pins out a claim that trusts unmarked data as the current owner's.
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    expect(localStorage.getItem(MARKER)).toBe('1')
  })

  it('still sweeps but leaves no marker when the claim stops being current mid-sweep', async () => {
    let answerKeys: () => void = () => {}
    vi.stubGlobal('caches', {
      keys: (): Promise<string[]> => new Promise((resolve) => (answerKeys = () => resolve([]))),
    })
    let current = true
    const claim = claimOfflineData('1', () => current)
    // A logout lands while the sweep is still out.
    current = false
    answerKeys()
    await claim

    // Pins out a claim that only asks before its sweep, or never asks.
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    expect(localStorage.getItem(MARKER)).toBeNull()
  })

  // Fable F-3: a Cache Storage that never answers held the sign-in forever.
  // Codex R3-H1: but going ahead anyway left the last account's responses for
  // the service worker to hand out. So it gives up and says so.
  it('gives up on a stuck sweep after a while, leaves no marker, and the sweep still finishes', async () => {
    let answerKeys: () => void = () => {}
    const runtime = byName.get('mygarage-runtime-x')!
    localStorage.setItem(MARKER, '1')
    vi.stubGlobal('caches', {
      keys: (): Promise<string[]> => new Promise((resolve) => (answerKeys = () => resolve(['mygarage-runtime-x']))),
      open: (): Promise<FakeCache> => Promise.resolve(runtime),
    })
    vi.useFakeTimers()
    let claimed: boolean | undefined
    try {
      void claimOfflineData('2').then((result) => {
        claimed = result
      })
      await vi.advanceTimersByTimeAsync(15_000)

      // red (19a13e4e)
      expect(claimed).toBe(false)
      expect(localStorage.getItem(MARKER)).toBeNull()
      for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    } finally {
      vi.useRealTimers()
    }
    // Nobody's claimed since, so the sweep carries on once Cache Storage wakes up.
    answerKeys()
    await vi.waitFor(() => expect(runtime.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`]))
  })

  // Codex R3-M1: and a sweep that outlives its claim stops at the next one,
  // since what's cached by then is that account's.
  it("stops a timed-out claim's sweep once a newer claim lands", async () => {
    let answerKeys: () => void = () => {}
    const runtime = byName.get('mygarage-runtime-x')!
    localStorage.setItem(MARKER, '1')
    vi.stubGlobal('caches', {
      keys: (): Promise<string[]> => new Promise((resolve) => (answerKeys = () => resolve(['mygarage-runtime-x']))),
      open: (): Promise<FakeCache> => Promise.resolve(runtime),
    })
    vi.useFakeTimers()
    try {
      void claimOfflineData('2')
      await vi.advanceTimersByTimeAsync(15_000)
    } finally {
      vi.useRealTimers()
    }
    localStorage.setItem(MARKER, '3')
    answerKeys()
    await new Promise((resolve) => setTimeout(resolve, 0))

    // red (19a13e4e)
    expect(runtime.urls()).toContain(`${ORIGIN}/api/vehicles`)
    expect(localStorage.getItem(MARKER)).toBe('3')
  })

  it('leaves the data and the marker alone with nobody to claim for', async () => {
    localStorage.setItem(MARKER, '1')
    await claimOfflineData(null)

    // Pins out a claim that treats null as a different owner.
    expect(localStorage.getItem('vehicle-cache-V1')).toBe('{}')
    expect(localStorage.getItem(MARKER)).toBe('1')
  })
})
