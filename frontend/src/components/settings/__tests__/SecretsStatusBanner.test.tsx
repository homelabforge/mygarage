/**
 * The secrets banner names what can't be read the way the Settings tabs do, so
 * an admin knows which field to re-enter. A key the client has no label for
 * (a newer backend) still shows, as its raw name.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, within } from '@testing-library/react'
import { createTestQueryClient, renderWithQueryClient } from '@/__tests__/queryClient'
import SecretsStatusBanner from '../SecretsStatusBanner'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn())

const h = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/services/api', () => ({ default: { get: h.get } }))

function answer(unreadable: string[], twoFactorUsers: string[] = []): void {
  h.get.mockResolvedValue({
    data: { keyring: 'ok', unreadable_keys: unreadable, unreadable_two_factor_users: twoFactorUsers },
  })
}

const SETTINGS_TITLE = "Some secret settings can't be read"
const ACCOUNTS_TITLE = "Some accounts' two-factor secrets can't be read"

beforeEach(() => {
  h.get.mockReset()
})

describe('SecretsStatusBanner labels', () => {
  it('names each unreadable secret by its label, not its setting key', async () => {
    answer(['gotify_token', 'llm_api_key', 'oidc_client_secret'])
    renderWithQueryClient(<SecretsStatusBanner />)

    const banner = await screen.findByRole('alert')
    const items = within(banner).getAllByRole('listitem').map((li) => li.textContent)
    expect(items).toEqual(['Gotify app token', 'AI provider API key', 'SSO client secret'])
    expect(banner).not.toHaveTextContent('gotify_token')
    expect(banner).not.toHaveTextContent('llm_api_key')
  })

  it('falls back to the raw key for a secret it has no label for', async () => {
    answer(['some_future_secret', 'ntfy_token'])
    renderWithQueryClient(<SecretsStatusBanner />)

    const banner = await screen.findByRole('alert')
    const items = within(banner).getAllByRole('listitem').map((li) => li.textContent)
    expect(items).toEqual(['some_future_secret', 'ntfy access token'])
  })

  it('a remount shows nothing until the fresh read lands, not the last list', async () => {
    // A key re-entered off the Settings page (a POI provider) never marks it
    // stale, so a cached list would show it as unreadable again.
    const client = createTestQueryClient()
    answer(['yelp_api_key'])
    const first = renderWithQueryClient(<SecretsStatusBanner />, { client })
    await screen.findByRole('alert')
    first.unmount()
    await new Promise((resolve) => setTimeout(resolve, 0))

    h.get.mockReturnValue(new Promise(() => {}))
    renderWithQueryClient(<SecretsStatusBanner />, { client })
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('names the accounts whose two-factor secret cannot be read', async () => {
    answer([], ['dana'])
    renderWithQueryClient(<SecretsStatusBanner />)

    const banner = await screen.findByRole('alert')
    expect(
      within(banner).getByText(/two-factor secrets can't be read with any of the current settings keys/),
    ).toBeInTheDocument()
    expect(within(banner).getByText('dana')).toBeInTheDocument()
  })

  it('says to put an old key back after the current one, not in place of it', async () => {
    // The first key source found wins, so setting MYGARAGE_SETTINGS_KEY to just the old key
    // would hide a key file's current key. Both paragraphs say where it goes.
    answer(['gotify_token'], ['dana'])
    renderWithQueryClient(<SecretsStatusBanner />)

    const banner = await screen.findByRole('alert')
    const advice = within(banner).getAllByText(
      /back after the current key, in the same place \(MYGARAGE_SETTINGS_KEY, or a key file such as settings\.key\), and restart MyGarage\./,
    )
    expect(advice).toHaveLength(2)
  })
})

describe('SecretsStatusBanner title', () => {
  it('titles a warning about accounts alone after the accounts', async () => {
    answer([], ['dana'])
    renderWithQueryClient(<SecretsStatusBanner />)

    const banner = await screen.findByRole('alert')
    expect(within(banner).getByText(ACCOUNTS_TITLE)).toBeInTheDocument()
    expect(within(banner).queryByText(SETTINGS_TITLE)).not.toBeInTheDocument()
  })

  it('keeps the secret settings title when a setting is unreadable too', async () => {
    answer(['gotify_token'], ['dana'])
    renderWithQueryClient(<SecretsStatusBanner />)

    const banner = await screen.findByRole('alert')
    expect(within(banner).getByText(SETTINGS_TITLE)).toBeInTheDocument()
    expect(within(banner).queryByText(ACCOUNTS_TITLE)).not.toBeInTheDocument()
  })

  it('keeps the secret settings title when the keyring is gone', async () => {
    // The server lists no accounts without a keyring, so both lists are empty here.
    h.get.mockResolvedValue({
      data: {
        keyring: 'unavailable',
        keyring_source: 'env',
        unreadable_keys: [],
        unreadable_two_factor_users: [],
      },
    })
    renderWithQueryClient(<SecretsStatusBanner />)

    const banner = await screen.findByRole('alert')
    expect(within(banner).getByText(SETTINGS_TITLE)).toBeInTheDocument()
    expect(within(banner).queryByText(ACCOUNTS_TITLE)).not.toBeInTheDocument()
  })
})
