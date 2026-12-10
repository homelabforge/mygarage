import { describe, it, expect, vi } from 'vitest'
import { render, screen, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const api = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/services/api', () => ({ default: api }))

import { FuelCommandStatus } from '../FuelCommandStatus'
import { deferred } from '../../../__tests__/deferred'

const LISTENING = {
  state: 'listening',
  error_code: null,
  description: null,
  since: '2026-09-23T00:00:00Z',
}

describe('FuelCommandStatus', () => {
  it('hides a status it was once shown when the endpoint then refuses', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    api.get.mockResolvedValueOnce({
      data: {
        state: 'listening',
        error_code: null,
        description: null,
        since: '2026-09-23T00:00:00Z',
      },
    })
    render(
      <QueryClientProvider client={client}>
        <FuelCommandStatus />
      </QueryClientProvider>,
    )
    expect(await screen.findByText('telegram.fuel.status.listening')).toBeInTheDocument()

    api.get.mockRejectedValueOnce({ response: { status: 403 } })
    await act(async () => {
      await client.refetchQueries({ queryKey: ['telegram-fuel-status'] })
    })

    await waitFor(() => expect(screen.queryByText('telegram.fuel.status.listening')).not.toBeInTheDocument())
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
  })

  it('says the status in a region that was there before it, and again after an outage', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const first = deferred<{ data: typeof LISTENING }>()
    api.get.mockReturnValueOnce(first.promise)
    render(
      <QueryClientProvider client={client}>
        <FuelCommandStatus />
      </QueryClientProvider>,
    )
    // Empty and waiting (and out of the layout), so the first answer lands in a
    // live region that's already there.
    const status = screen.getByRole('status')
    expect(status).toBeEmptyDOMElement()
    expect(status).toHaveClass('sr-only')

    await act(async () => {
      first.resolve({ data: LISTENING })
    })
    await waitFor(() => expect(status).toHaveTextContent('telegram.fuel.status.listening'))
    expect(screen.getByRole('status')).toBe(status)
    expect(status).not.toHaveClass('sr-only')

    // A failed poll hides it; the next good one brings it back in the same region.
    api.get.mockRejectedValueOnce(new Error('502'))
    await act(async () => {
      await client.refetchQueries({ queryKey: ['telegram-fuel-status'] })
    })
    await waitFor(() => expect(status).toBeEmptyDOMElement())
    api.get.mockResolvedValueOnce({ data: LISTENING })
    await act(async () => {
      await client.refetchQueries({ queryKey: ['telegram-fuel-status'] })
    })
    await waitFor(() => expect(status).toHaveTextContent('telegram.fuel.status.listening'))
    expect(screen.getByRole('status')).toBe(status)
  })
})
