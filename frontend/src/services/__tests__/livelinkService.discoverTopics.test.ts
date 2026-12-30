import { describe, it, expect, vi } from 'vitest'
import { livelinkService } from '../livelinkService'
import api from '../api'

vi.mock('../api', () => ({
  default: {
    post: vi.fn(),
  },
}))

// The api instance has no timeout, so a stuck discovery held the add-sensor
// form's Add button off until the browser gave up.
describe('livelinkService.discoverTopics', () => {
  it('gives up 20 s after the listen should have answered', async () => {
    vi.mocked(api.post).mockResolvedValue({ data: [] })

    await livelinkService.discoverTopics('mygarage/rv/#', 5)
    await livelinkService.discoverTopics('#')

    expect(vi.mocked(api.post).mock.calls).toStrictEqual([
      ['/livelink/topic-discovery', { prefix: 'mygarage/rv/#', seconds: 5 }, { timeout: 25_000 }],
      ['/livelink/topic-discovery', { prefix: '#', seconds: 15 }, { timeout: 35_000 }],
    ])
  })
})
