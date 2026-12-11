import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { claimOfflineData, forgetOfflineData, ownsOfflineData } from '../offlineData'
import { controllerKeepsNoAccountData } from '../swCapability'

// Whether the worker in charge keeps account data (#332). This release's
// doesn't, so nothing waits on Cache Storage; an older one does.
vi.mock('../swCapability', () => ({ controllerKeepsNoAccountData: vi.fn() }))
const keepsNone = vi.mocked(controllerKeepsNoAccountData)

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
  keepsNone.mockReset()
  keepsNone.mockResolvedValue(true)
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

// Lets a background sweep run as far as it can.
async function flush(): Promise<void> {
  for (let i = 0; i < 10; i++) await new Promise((done) => setTimeout(done, 0))
}

// A Cache Storage whose keys() waits for the test, over the usual caches.
function holdKeys(): () => void {
  let answer: () => void = () => {}
  vi.stubGlobal('caches', {
    keys: (): Promise<string[]> => new Promise((resolve) => (answer = () => resolve([...byName.keys()]))),
    open: (name: string): Promise<FakeCache> => Promise.resolve(byName.get(name)!),
  })
  return () => answer()
}

describe('forgetOfflineData', () => {
  // Preservation.
  it('drops every offline copy and keeps the preferences', () => {
    forgetOfflineData()

    // Pins out a forget that only knows analytics-cache- (the old forgetAllAnalytics).
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    for (const key of PREFS) expect(localStorage.getItem(key)).toBe('{}')
  })

  it('returns before Cache Storage has answered, copies already gone', () => {
    holdKeys()
    keepsNone.mockResolvedValue(false)

    // red (983fdd2b): it handed back a promise that waited on the caches.
    expect(forgetOfflineData()).toBeUndefined()
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
  })

  it("leaves Cache Storage alone under this release's worker", async () => {
    forgetOfflineData()
    await flush()

    // red (983fdd2b)
    expect(byName.get('mygarage-runtime-x')!.urls()).toHaveLength(2)
  })

  // Preservation of what it deletes, now in the background.
  it("under an older worker, deletes only the runtime cache's API entries", async () => {
    keepsNone.mockResolvedValue(false)
    forgetOfflineData()

    await vi.waitFor(() => expect(byName.get('mygarage-runtime-x')!.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`]))
    expect(byName.get('mygarage-static-x')!.urls()).toStrictEqual([`${ORIGIN}/api/vehicles`, `${ORIGIN}/assets/a.js`])
  })

  // Codex R2-M3: a logout sweep that ran late deleted the next account's
  // responses. Once someone's claimed the copies they're theirs.
  it("under an older worker, a late sweep leaves a claimed account's entries alone", async () => {
    keepsNone.mockResolvedValue(false)
    const answerKeys = holdKeys()
    forgetOfflineData()
    await flush()
    localStorage.setItem(MARKER, '2')
    answerKeys()
    await flush()

    // red (983fdd2b)
    expect(byName.get('mygarage-runtime-x')!.urls()).toContain(`${ORIGIN}/api/vehicles`)
  })

  // Preservation.
  it('copes with no CacheStorage at all', async () => {
    keepsNone.mockResolvedValue(false)
    vi.stubGlobal('caches', undefined)
    expect(() => forgetOfflineData()).not.toThrow()
    await flush()
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
  })

  // Preservation.
  it('still clears the old worker cache when localStorage throws', async () => {
    keepsNone.mockResolvedValue(false)
    vi.spyOn(Storage.prototype, 'key').mockImplementation(() => {
      throw new Error('blocked')
    })

    // Pins out a single try around both passes, where a storage failure skips the caches.
    expect(() => forgetOfflineData()).not.toThrow()
    await vi.waitFor(() => expect(byName.get('mygarage-runtime-x')!.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`]))
  })
})

describe('claimOfflineData', () => {
  // Preservation.
  it('keeps the data for the same owner', async () => {
    localStorage.setItem(MARKER, '1')
    await claimOfflineData('1')

    // Pins out a claim that wipes on every load.
    expect(localStorage.getItem('vehicle-cache-V1')).toBe('{}')
    expect(byName.get('mygarage-runtime-x')!.urls()).toHaveLength(2)
    expect(localStorage.getItem(MARKER)).toBe('1')
    expect(keepsNone).not.toHaveBeenCalled()
  })

  it("claims for someone else at once under this release's worker, Cache Storage or not", async () => {
    localStorage.setItem(MARKER, '1')
    holdKeys()
    let claimed = false
    void claimOfflineData('2').then(() => {
      claimed = true
    })
    await flush()

    // red (983fdd2b): it waited on the sweep, which never came back.
    expect(claimed).toBe(true)
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    expect(localStorage.getItem(MARKER)).toBe('2')
  })

  // Preservation: 983fdd2b waits for the sweep too.
  it('under an older worker, waits for its sweep before setting the marker', async () => {
    keepsNone.mockResolvedValue(false)
    localStorage.setItem(MARKER, '1')
    const answerKeys = holdKeys()
    let claimed = false
    void claimOfflineData('2').then(() => {
      claimed = true
    })
    await flush()
    expect(claimed).toBe(false)
    expect(localStorage.getItem(MARKER)).toBeNull()

    answerKeys()
    await vi.waitFor(() => expect(claimed).toBe(true))
    expect(localStorage.getItem(MARKER)).toBe('2')
    expect(byName.get('mygarage-runtime-x')!.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`])
  })

  // Fable F-1: a hung Cache Storage also stops the new worker installing, so
  // nothing else would ever let this go.
  it('under an older worker, goes ahead after 15 s when the sweep never comes back', async () => {
    keepsNone.mockResolvedValue(false)
    localStorage.setItem(MARKER, '1')
    const answerKeys = holdKeys()
    vi.useFakeTimers()
    try {
      let claimed = false
      void claimOfflineData('2').then(() => {
        claimed = true
      })
      await vi.advanceTimersByTimeAsync(15_000)

      // red (983fdd2b): it failed the claim and left no marker.
      expect(claimed).toBe(true)
      expect(localStorage.getItem(MARKER)).toBe('2')

      // Fable F-3: when the sweep does wake up, the marker it finds is the
      // claim's own, and A's answers still go.
      answerKeys()
      await vi.advanceTimersByTimeAsync(0)
      await vi.waitFor(() => expect(byName.get('mygarage-runtime-x')!.urls()).toStrictEqual([`${ORIGIN}/assets/a.js`]))
    } finally {
      vi.useRealTimers()
    }
  })

  // Preservation: 983fdd2b releases first too.
  it('lets go of the marker before its first await', () => {
    localStorage.setItem(MARKER, '1')
    keepsNone.mockReturnValue(new Promise(() => {}))
    void claimOfflineData('2')

    expect(localStorage.getItem(MARKER)).toBeNull()
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
  })

  // Preservation.
  it('wipes data an older build left with no marker', async () => {
    await claimOfflineData('1')

    // Pins out a claim that trusts unmarked data as the current owner's.
    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    expect(localStorage.getItem(MARKER)).toBe('1')
  })

  // Preservation.
  it('leaves no marker when the claim stops being current while it waits', async () => {
    let answer: (keepsNoneAnswer: boolean) => void = () => {}
    keepsNone.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    let current = true
    const claim = claimOfflineData('1', () => current)
    // A logout lands while the claim is still asking.
    current = false
    answer(true)
    await claim

    for (const key of COPIES) expect(localStorage.getItem(key)).toBeNull()
    expect(localStorage.getItem(MARKER)).toBeNull()
  })

  // Preservation.
  it('leaves the data and the marker alone with nobody to claim for', async () => {
    localStorage.setItem(MARKER, '1')
    await claimOfflineData(null)

    // Pins out a claim that treats null as a different owner.
    expect(localStorage.getItem('vehicle-cache-V1')).toBe('{}')
    expect(localStorage.getItem(MARKER)).toBe('1')
  })
})

describe('ownsOfflineData', () => {
  it('is true only while the marker names that owner', () => {
    expect(ownsOfflineData('1')).toBe(false)
    localStorage.setItem(MARKER, '1')
    expect(ownsOfflineData('1')).toBe(true)
    expect(ownsOfflineData('2')).toBe(false)
    expect(ownsOfflineData(null)).toBe(false)
  })

  it("is false when the marker can't be read", () => {
    localStorage.setItem(MARKER, '1')
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    expect(ownsOfflineData('1')).toBe(false)
  })
})
