/**
 * The real react-i18next hands every useTranslation a new `t` on each
 * languageChanged, and a Number Format change (from this tab or a ping from
 * another one) announces itself that way. The settings tabs used to reload
 * their form on a new `t`, which put the stored values back over an edit still
 * waiting on its one second autosave, and then saved those.
 */
import { useEffect, type ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { SettingsProvider, useSettings } from '@/contexts/SettingsContext'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

vi.mock('sonner', () => ({
  toast: { loading: vi.fn(() => 'toast-id'), success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))

// Like the real library: each languageChanged gives every mounted
// useTranslation a new `t`, even when the language stays the same.
const i18nMock = vi.hoisted(() => {
  const renewers = new Set<() => void>()
  const i18n = {
    language: 'en',
    changeLanguage: () => Promise.resolve(),
    emit: (event: string): boolean => {
      if (event === 'languageChanged') for (const renew of [...renewers]) renew()
      return true
    },
  }
  return { i18n, renewers }
})
vi.mock('react-i18next', async () => {
  const { useEffect: useMountEffect, useState } = await vi.importActual<typeof import('react')>('react')
  const makeT = () => (key: string): string => key
  return {
    useTranslation: () => {
      const [t, setT] = useState(makeT)
      useMountEffect(() => {
        const renew = (): void => setT(makeT)
        i18nMock.renewers.add(renew)
        return () => {
          i18nMock.renewers.delete(renew)
        }
      }, [])
      return { t, i18n: i18nMock.i18n }
    },
    Trans: ({ children }: { children: React.ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

// What the Integrations tab needs around it, as in its own suite.
vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ isAuthenticated: true, isAdmin: true, authMode: 'local', user: {} }),
}))
vi.mock('@/services/livelinkService', () => ({
  livelinkService: {
    getSettings: vi.fn().mockResolvedValue({ enabled: false }),
    getDevices: vi.fn().mockResolvedValue({ total: 0, online_count: 0, devices: [] }),
    getDeviceFirmwareStatus: vi.fn().mockResolvedValue([]),
  },
}))
vi.mock('../../settings/WidgetKeysPanel', () => ({ default: () => null }))
vi.mock('../../livelink/LiveLinkIntegrationsCard', () => ({ default: () => null }))
vi.mock('../../livelink/settings/LiveLinkSettingsDrawers', () => ({ default: () => null }))
vi.mock('../../livelink/AddSourceDrawer', () => ({ default: () => null }))

import api from '@/services/api'
import SettingsNotificationsTab from '../SettingsNotificationsTab'
import SettingsIntegrationsTab from '../SettingsIntegrationsTab'
import SettingsFilesTab from '../SettingsFilesTab'

const mockedApi = vi.mocked(api)

// What GET /settings holds right now.
let stored: { key: string; value: string }[] = []

beforeEach(() => {
  vi.clearAllMocks()
  stored = []
  mockedApi.get.mockImplementation(async (url: string) => {
    if (url === '/settings') return { data: { settings: stored } }
    if (url === '/notifications/telegram/fuel-commands') {
      return { data: { state: 'off', error_code: null, description: null, since: '2026-12-26T00:00:00Z' } }
    }
    if (url === '/settings/upload-limits') throw new Error('not under test')
    return { data: {} }
  })
  mockedApi.post.mockResolvedValue({ data: {} })
})

/** Makes the tab the active one the way pages/Settings.tsx does, so its autosave runs. */
function Active({ id, children }: { id: string; children: ReactElement }): ReactElement {
  const { setCurrentTabId } = useSettings()
  useEffect(() => {
    setCurrentTabId(id)
  }, [id, setCurrentTabId])
  return children
}

function renderTab(id: string, tab: ReactElement): void {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <SettingsProvider>
        <Active id={id}>{tab}</Active>
      </SettingsProvider>
    </QueryClientProvider>,
  )
}

/** What useDecimalSeparatorSync sends when the number format changes. */
function numberFormatChanged(): void {
  act(() => {
    i18nMock.i18n.emit('languageChanged')
  })
}

const settingsReads = (): number => mockedApi.get.mock.calls.filter(([url]) => url === '/settings').length

/** The settings the autosave posted, once its one second debounce is up. */
async function autosaved(): Promise<Record<string, string>> {
  await waitFor(() => expect(mockedApi.post).toHaveBeenCalled(), { timeout: 3000 })
  const [url, body] = mockedApi.post.mock.calls.at(-1) as [string, { settings: Record<string, string> }]
  expect(url).toBe('/settings/batch')
  return body.settings
}

describe('a new t while a settings edit waits on its autosave', () => {
  it('Notifications: an edited ntfy topic stays in the box and is what gets saved', async () => {
    stored = [
      { key: 'ntfy_enabled', value: 'true' },
      { key: 'ntfy_server', value: 'https://ntfy.sh' },
      { key: 'ntfy_topic', value: 'garage' },
    ]
    renderTab('notifications', <SettingsNotificationsTab />)
    const topic = await screen.findByLabelText('ntfy.misc.topicLabel')
    await waitFor(() => expect(topic).toHaveValue('garage'))

    await userEvent.type(topic, '-alerts')
    numberFormatChanged()

    expect((await autosaved()).ntfy_topic).toBe('garage-alerts')
    expect(screen.getByLabelText('ntfy.misc.topicLabel')).toHaveValue('garage-alerts')
    expect(settingsReads()).toBe(1)
  })

  it('Integrations: an edited recalls URL stays in the box and is what gets saved', async () => {
    stored = [{ key: 'nhtsa_recalls_api_url', value: 'https://recalls.example.test' }]
    renderTab('integrations', <SettingsIntegrationsTab />)
    const url = await screen.findByLabelText('integrationsTab.nhtsaRecallsApiUrl')
    await waitFor(() => expect(url).toHaveValue('https://recalls.example.test'))

    await userEvent.type(url, '/v2')
    numberFormatChanged()

    expect((await autosaved()).nhtsa_recalls_api_url).toBe('https://recalls.example.test/v2')
    expect(screen.getByLabelText('integrationsTab.nhtsaRecallsApiUrl')).toHaveValue('https://recalls.example.test/v2')
    expect(settingsReads()).toBe(1)
  })

  it('Files: a sticker switch turned off stays off and is what gets saved', async () => {
    stored = [
      { key: 'window_sticker_enabled', value: 'true' },
      { key: 'window_sticker_ocr_enabled', value: 'true' },
    ]
    renderTab('files', <SettingsFilesTab />)
    const ocr = await screen.findByRole('checkbox', { name: 'files.enableOCR' })
    expect(ocr).toBeChecked()

    fireEvent.click(ocr)
    numberFormatChanged()

    expect(await autosaved()).toEqual({ window_sticker_enabled: 'true', window_sticker_ocr_enabled: 'false' })
    expect(screen.getByRole('checkbox', { name: 'files.enableOCR' })).not.toBeChecked()
    expect(settingsReads()).toBe(1)
  })
})
