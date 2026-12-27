import { useEffect } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { SettingsProvider, useSettings } from '@/contexts/SettingsContext'

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

const toast = vi.hoisted(() => ({ loading: vi.fn(() => 'toast-id'), success: vi.fn(), error: vi.fn() }))
vi.mock('sonner', () => ({ toast }))

// One stable `t` for the file. A new one, like a language change brings, no
// longer reloads the tab; SettingsTabs.newTranslator.test.tsx covers that.
vi.mock('react-i18next', () => {
  const stableT = (key: string) => key
  return {
    useTranslation: () => ({
      t: stableT,
      i18n: { language: 'en', changeLanguage: () => Promise.resolve() },
    }),
    Trans: ({ children }: { children: React.ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

import api from '@/services/api'
import { setActiveLocale } from '@/constants/i18n'
import SettingsNotificationsTab from '../SettingsNotificationsTab'

const mockedApi = vi.mocked(api)

// SettingsNotificationsTab's auto-save only fires once SettingsContext knows
// this tab is the active one (mirrors what pages/Settings.tsx does for the
// real tab switcher).
function ActiveNotificationsTab() {
  const { setCurrentTabId } = useSettings()
  useEffect(() => {
    setCurrentTabId('notifications')
  }, [setCurrentTabId])
  return <SettingsNotificationsTab />
}

function renderTab(): void {
  // The Telegram section's status line is a query.
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <SettingsProvider>
        <ActiveNotificationsTab />
      </SettingsProvider>
    </QueryClientProvider>,
  )
}

const FUEL_STATUS = { state: 'off', error_code: null, description: null, since: '2026-09-23T00:00:00Z' }

/** The settings list for GET /settings; the poller's state for its own URL. */
function answerGet(settings: Array<{ key: string; value: string }>): void {
  mockedApi.get.mockImplementation(async (url: string) =>
    url === '/notifications/telegram/fuel-commands'
      ? { data: FUEL_STATUS }
      : { data: { settings } },
  )
}

describe('SettingsNotificationsTab — DEF-low settings (Task 17)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    answerGet([{ key: 'ntfy_enabled', value: 'true' }])
    mockedApi.post.mockResolvedValue({ data: {} })
  })

  it('defaults notify_def_low to enabled and the threshold to 25 when unset', async () => {
    renderTab()

    await screen.findByText('events.defLow.group')

    expect(screen.getByRole('checkbox', { name: 'events.defLow.label' })).toBeChecked()
    expect(screen.getByDisplayValue('25')).toBeInTheDocument()
  })

  it('changing the threshold and toggling DEF-low off lands in the saved batch payload', async () => {
    renderTab()

    await screen.findByText('events.defLow.group')

    // Change the percent field while the toggle is still on: the field
    // disables itself once the toggle flips off (as the days fields do), so
    // order matters here.
    const percent = screen.getByDisplayValue('25')
    fireEvent.change(percent, { target: { value: '40' } })
    fireEvent.blur(percent)
    fireEvent.click(screen.getByRole('checkbox', { name: 'events.defLow.label' }))

    // Auto-save is debounced 1s (see SettingsContext.triggerSave).
    await waitFor(() => expect(mockedApi.post).toHaveBeenCalled(), { timeout: 3000 })

    const lastCall = mockedApi.post.mock.calls[mockedApi.post.mock.calls.length - 1]
    const [url, body] = lastCall as [string, { settings: Record<string, string> }]
    expect(url).toBe('/settings/batch')
    expect(body.settings.notify_def_low).toBe('false')
    expect(body.settings.notify_def_low_threshold_percent).toBe('40')
  })
})

describe('SettingsNotificationsTab: the removed lead-time keys (D1c)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // The two rows stay in the table as orphans (no migration), so GET still
    // returns them.
    answerGet([
      { key: 'ntfy_enabled', value: 'true' },
      { key: 'notify_service_days', value: '30' },
      { key: 'notify_service_miles', value: '500' },
    ])
    mockedApi.post.mockResolvedValue({ data: {} })
  })

  it('never sends notify_service_days or notify_service_miles in the batch save', async () => {
    renderTab()

    await screen.findByText('events.defLow.group')
    const percent = screen.getByDisplayValue('25')
    fireEvent.change(percent, { target: { value: '40' } })
    fireEvent.blur(percent)

    await waitFor(() => expect(mockedApi.post).toHaveBeenCalled(), { timeout: 3000 })
    const [url, body] = mockedApi.post.mock.calls.at(-1) as [string, { settings: Record<string, string> }]
    expect(url).toBe('/settings/batch')
    expect(body.settings.notify_def_low_threshold_percent).toBe('40')
    expect(body.settings).not.toHaveProperty('notify_service_days')
    expect(body.settings).not.toHaveProperty('notify_service_miles')
  })
})

describe('SettingsNotificationsTab — Telegram fuel commands', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    answerGet([
          { key: 'telegram_enabled', value: 'true' },
          { key: 'telegram_inbound_enabled', value: 'true' },
        ])
    mockedApi.post.mockResolvedValue({ data: {} })
  })

  it('loads the fuel commands switch and saves it with the rest of Telegram', async () => {
    renderTab()
    fireEvent.click(await screen.findByRole('button', { name: /Telegram/ }))

    const toggle = screen.getByRole('checkbox', { name: 'telegram.fuel.enable' })
    expect(toggle).toBeChecked()
    fireEvent.click(toggle)

    await waitFor(() => expect(mockedApi.post).toHaveBeenCalled(), { timeout: 3000 })
    const [url, body] = mockedApi.post.mock.calls.at(-1) as [string, { settings: Record<string, string> }]
    expect(url).toBe('/settings/batch')
    expect(body.settings.telegram_inbound_enabled).toBe('false')
  })
})

describe('SettingsNotificationsTab: the settings load error', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  // Regression guard: the only thing that says the settings never came.
  it('says so when GET /settings fails', async () => {
    mockedApi.get.mockImplementation(async (url: string) => {
      if (url === '/notifications/telegram/fuel-commands') return { data: FUEL_STATUS }
      throw new Error('down')
    })
    renderTab()

    expect(await screen.findByText('notifications.loadError')).toBeInTheDocument()
  })
})

describe('SettingsNotificationsTab — a switch stored as another on word', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApi.post.mockResolvedValue({ data: {} })
  })

  // Rows written before the writers normalised to "true"/"false" can hold
  // "1"; the backend reads that as on, so the tab must too.
  it('shows ntfy_enabled stored as "1" as on, and offers the event switches', async () => {
    answerGet([{ key: 'ntfy_enabled', value: '1' }])
    renderTab()

    expect(await screen.findByRole('checkbox', { name: 'ntfy.enable' })).toBeChecked()
    // The event card only opens once some service reads as on.
    expect(screen.getByText('events.defLow.group')).toBeInTheDocument()
  })
})

describe('SettingsNotificationsTab: a number box that is out of range', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApi.post.mockResolvedValue({ data: {} })
  })

  const openAdvanced = async (): Promise<HTMLInputElement> => {
    await screen.findByText('events.defLow.group')
    fireEvent.click(screen.getByText('events.card.advanced'))
    return document.getElementById('notification_retry_attempts') as HTMLInputElement
  }

  it('refuses to save while retry attempts reads 15, then saves once it is fixed', async () => {
    // Save used to post whatever the form held, with the box still showing its error.
    answerGet([{ key: 'ntfy_enabled', value: 'true' }])
    renderTab()
    const attempts = await openAdvanced()
    fireEvent.change(attempts, { target: { value: '15' } })
    fireEvent.blur(attempts)
    fireEvent.click(screen.getByRole('checkbox', { name: 'events.defLow.label' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('notifications.fixNumbers', { id: 'toast-id' }), {
      timeout: 3000,
    })
    expect(mockedApi.post).not.toHaveBeenCalled()

    // Back to the stored 3: nothing in the form changes, so the held toggle has to go up on its own.
    fireEvent.change(attempts, { target: { value: '3' } })
    fireEvent.blur(attempts)
    await waitFor(() => expect(mockedApi.post).toHaveBeenCalled(), { timeout: 3000 })
    const [, body] = mockedApi.post.mock.calls.at(-1) as [string, { settings: Record<string, string> }]
    expect(body.settings.notification_retry_attempts).toBe('3')
    expect(body.settings.notify_def_low).toBe('false')
  })

  it('de: a stored 1.234 second delay saves back as 1.234', async () => {
    setActiveLocale('de')
    try {
      answerGet([
        { key: 'ntfy_enabled', value: 'true' },
        { key: 'notification_retry_delay', value: '1.234' },
      ])
      renderTab()
      await openAdvanced()
      expect(screen.getByDisplayValue('1,234')).toBeInTheDocument()
      fireEvent.click(screen.getByRole('checkbox', { name: 'events.defLow.label' }))
      await waitFor(() => expect(mockedApi.post).toHaveBeenCalled(), { timeout: 3000 })
      const [, body] = mockedApi.post.mock.calls.at(-1) as [string, { settings: Record<string, string> }]
      expect(body.settings.notification_retry_delay).toBe('1.234')
      expect(toast.error).not.toHaveBeenCalled()
    } finally {
      act(() => {
        setActiveLocale('en')
      })
    }
  })
})

describe('SettingsNotificationsTab: a blank stored switch (B5-3)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApi.post.mockResolvedValue({ data: {} })
  })

  // The dispatcher reads blank as the seeded value, so the card must too.
  it('shows notify_def_low stored blank as on, its default', async () => {
    answerGet([
      { key: 'ntfy_enabled', value: 'true' },
      { key: 'notify_def_low', value: '' },
    ])
    renderTab()

    await screen.findByText('events.defLow.group')
    expect(screen.getByRole('checkbox', { name: 'events.defLow.label' })).toBeChecked()
  })
})

describe('SettingsNotificationsTab: a value the server refuses (PR0-5)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    answerGet([{ key: 'ntfy_enabled', value: 'true' }])
  })

  it("names the refused setting in the toast, from the 422's detail", async () => {
    const detail = "Setting 'notify_insurance_days' must be a whole number"
    mockedApi.post.mockRejectedValue({
      isAxiosError: true,
      message: 'Request failed',
      response: { status: 422, data: { detail } },
    })
    renderTab()

    await screen.findByText('events.defLow.group')
    fireEvent.click(screen.getByRole('checkbox', { name: 'events.defLow.label' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalled(), { timeout: 3000 })
    expect(toast.error).toHaveBeenLastCalledWith(
      `settingsContext.saveError: ${detail}`,
      { id: 'toast-id' },
    )
  })

  it('keeps the plain message for a failure without a detail', async () => {
    mockedApi.post.mockRejectedValue({ isAxiosError: true, message: 'Network Error' })
    renderTab()

    await screen.findByText('events.defLow.group')
    fireEvent.click(screen.getByRole('checkbox', { name: 'events.defLow.label' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalled(), { timeout: 3000 })
    expect(toast.error).toHaveBeenLastCalledWith('settingsContext.saveError', { id: 'toast-id' })
  })
})
