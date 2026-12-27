import { useState, useEffect, useCallback, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { CheckCircle, AlertCircle } from 'lucide-react'
import { SaveRefusedError, useSettings } from '@/contexts/SettingsContext'
import api from '@/services/api'
import { isSettingOn } from '@/utils/settingSwitch'
import {
  NotificationSubTabs,
  type NotificationSubTab,
  EventNotificationsCard,
  NtfyConfig,
  GotifyConfig,
  PushoverConfig,
  SlackConfig,
  DiscordConfig,
  MatrixConfig,
  TelegramConfig,
  EmailConfig,
} from '@/components/notifications'

type SettingRecord = {
  key: string
  value: string | null
}

type SettingsResponse = {
  settings: SettingRecord[]
}

type TestResult = {
  success: boolean
  message: string
}

// All notification-related settings keys
const NOTIFICATION_SETTINGS_KEYS = [
  // Service toggles and configs
  'ntfy_enabled', 'ntfy_server', 'ntfy_topic', 'ntfy_token',
  'gotify_enabled', 'gotify_server', 'gotify_token',
  'pushover_enabled', 'pushover_user_key', 'pushover_api_token',
  'slack_enabled', 'slack_webhook_url',
  'discord_enabled', 'discord_webhook_url',
  'matrix_enabled', 'matrix_homeserver', 'matrix_access_token', 'matrix_room_id',
  'telegram_enabled', 'telegram_bot_token', 'telegram_chat_id', 'telegram_inbound_enabled',
  'email_enabled', 'email_smtp_host', 'email_smtp_port', 'email_smtp_user',
  'email_smtp_password', 'email_smtp_tls', 'email_from', 'email_to',
  // Event toggles
  'notify_recalls', 'notify_service_due', 'notify_service_overdue',
  'notify_insurance_expiring', 'notify_warranty_expiring', 'notify_milestones',
  'notify_insurance_days', 'notify_warranty_days',
  'notify_def_low', 'notify_def_low_threshold_percent',
  // Retry settings
  'notification_retry_attempts', 'notification_retry_delay',
]

// Default values for settings
const DEFAULT_SETTINGS: Record<string, string> = {
  ntfy_enabled: 'false',
  ntfy_server: '',
  ntfy_topic: '',
  ntfy_token: '',
  gotify_enabled: 'false',
  gotify_server: '',
  gotify_token: '',
  pushover_enabled: 'false',
  pushover_user_key: '',
  pushover_api_token: '',
  slack_enabled: 'false',
  slack_webhook_url: '',
  discord_enabled: 'false',
  discord_webhook_url: '',
  matrix_enabled: 'false',
  matrix_homeserver: '',
  matrix_access_token: '',
  matrix_room_id: '',
  telegram_enabled: 'false',
  telegram_bot_token: '',
  telegram_chat_id: '',
  telegram_inbound_enabled: 'false',
  email_enabled: 'false',
  email_smtp_host: '',
  email_smtp_port: '587',
  email_smtp_user: '',
  email_smtp_password: '',
  email_smtp_tls: 'true',
  email_from: '',
  email_to: '',
  notify_recalls: 'true',
  notify_service_due: 'true',
  notify_service_overdue: 'true',
  notify_insurance_expiring: 'true',
  notify_warranty_expiring: 'true',
  notify_milestones: 'false',
  notify_insurance_days: '30',
  notify_warranty_days: '30',
  notify_def_low: 'true',
  notify_def_low_threshold_percent: '25',
  notification_retry_attempts: '3',
  notification_retry_delay: '2.0',
}

export default function SettingsNotificationsTab() {
  const { t } = useTranslation('settings')
  const [loading, setLoading] = useState(true)
  const { triggerSave, registerSaveHandler, unregisterSaveHandler } = useSettings()
  const [activeSubTab, setActiveSubTab] = useState<NotificationSubTab>('ntfy')
  const [testingService, setTestingService] = useState<NotificationSubTab | null>(null)
  const [message, setMessage] = useState<{ type: 'success' | 'error', text: string } | null>(null)

  const [formData, setFormData] = useState<Record<string, string>>(DEFAULT_SETTINGS)
  const [loadedFormData, setLoadedFormData] = useState<Record<string, string> | null>(null)
  // Number boxes on screen that hold text that can't be saved, by id.
  const [invalidBoxes, setInvalidBoxes] = useState<ReadonlySet<string>>(() => new Set())
  // A save was turned away for a bad box. Once the boxes are fine it goes again,
  // since fixing a box back to its stored value changes nothing that would trigger one.
  const refusedRef = useRef(false)

  const handleNumberValidity = useCallback((id: string, valid: boolean) => {
    setInvalidBoxes(prev => {
      // Already where it should be: keep the same set so nothing re-renders.
      if (prev.has(id) === !valid) return prev
      const next = new Set(prev)
      if (valid) next.delete(id)
      else next.add(id)
      return next
    })
  }, [])

  // The loader reads t through a ref. A new t comes with every language or
  // number format change, and reloading then would wipe unsaved edits.
  const tRef = useRef(t)
  useEffect(() => {
    tRef.current = t
  }, [t])

  const loadSettings = useCallback(async () => {
    try {
      const response = await api.get('/settings')
      const data: SettingsResponse = response.data

      const settingsMap: Record<string, string> = {}
      data.settings.forEach((setting) => {
        if (NOTIFICATION_SETTINGS_KEYS.includes(setting.key)) {
          settingsMap[setting.key] = setting.value || ''
        }
      })

      // A blank stored value reads as the default, as the backend reads it,
      // so a blank switch shows the state notifications actually follow.
      const newFormData = { ...DEFAULT_SETTINGS }
      for (const key of NOTIFICATION_SETTINGS_KEYS) {
        if (settingsMap[key] !== undefined && settingsMap[key].trim() !== '') {
          newFormData[key] = settingsMap[key]
        }
      }

      setFormData(newFormData)
      setLoadedFormData(newFormData)
    } catch {
      setMessage({ type: 'error', text: tRef.current('notifications.loadError') })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    loadSettings()
  }, [loadSettings])

  const handleSave = useCallback(async () => {
    if (invalidBoxes.size > 0) {
      refusedRef.current = true
      throw new SaveRefusedError(t('notifications.fixNumbers'))
    }
    // A refusal reaches SettingsContext as it is, so its toast names the value.
    await api.post('/settings/batch', {
      settings: formData,
    })
  }, [formData, invalidBoxes, t])

  // Register save handler
  useEffect(() => {
    registerSaveHandler('notifications', handleSave)
    return () => unregisterSaveHandler('notifications')
  }, [handleSave, registerSaveHandler, unregisterSaveHandler])

  // Auto-save when form data changes (after initial load)
  useEffect(() => {
    if (!loadedFormData) return

    if (JSON.stringify(formData) !== JSON.stringify(loadedFormData)) {
      triggerSave()
      setLoadedFormData(formData)
    }
  }, [formData, loadedFormData, triggerSave])

  useEffect(() => {
    if (invalidBoxes.size > 0 || !refusedRef.current) return
    refusedRef.current = false
    triggerSave()
  }, [invalidBoxes, triggerSave])

  const handleSettingChange = (key: string, value: boolean) => {
    setFormData(prev => ({ ...prev, [key]: value ? 'true' : 'false' }))
  }

  const handleTextChange = (key: string, value: string) => {
    setFormData(prev => ({ ...prev, [key]: value }))
  }

  const handleTestService = async (service: NotificationSubTab) => {
    setTestingService(service)
    setMessage(null)

    try {
      const response = await api.post<TestResult>(`/notifications/test/${service}`)
      const result = response.data

      if (result.success) {
        setMessage({ type: 'success', text: result.message })
      } else {
        setMessage({ type: 'error', text: result.message })
      }
      setTimeout(() => setMessage(null), 5000)
    } catch {
      setMessage({ type: 'error', text: t('notifications.testFailed', { service }) })
    } finally {
      setTestingService(null)
    }
  }

  const enabledServices: Record<NotificationSubTab, boolean> = {
    ntfy: isSettingOn(formData.ntfy_enabled),
    gotify: isSettingOn(formData.gotify_enabled),
    pushover: isSettingOn(formData.pushover_enabled),
    slack: isSettingOn(formData.slack_enabled),
    discord: isSettingOn(formData.discord_enabled),
    matrix: isSettingOn(formData.matrix_enabled),
    telegram: isSettingOn(formData.telegram_enabled),
    email: isSettingOn(formData.email_enabled),
  }

  const hasAnyServiceEnabled = Object.values(enabledServices).some(Boolean)

  if (loading) {
    return (
      <div className="flex justify-center items-center min-h-[200px]">
        <div className="text-garage-text-muted">{t('notifications.loading')}</div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Success/Error Messages */}
      {message && (
        <div
          className={`p-4 rounded-lg border flex items-start gap-2 ${
            message.type === 'success'
              ? 'bg-success-500/10 border-success-500 text-success-500'
              : 'bg-danger-500/10 border-danger-500 text-danger-500'
          }`}
        >
          {message.type === 'success' ? (
            <CheckCircle className="w-5 h-5 mt-0.5" />
          ) : (
            <AlertCircle className="w-5 h-5 mt-0.5" />
          )}
          <div>{message.text}</div>
        </div>
      )}

      {/* Service Sub-tabs */}
      <NotificationSubTabs
        activeSubTab={activeSubTab}
        onSubTabChange={setActiveSubTab}
        enabledServices={enabledServices}
      />

      {/* Two-column layout */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Left column: Service Configuration */}
        <div>
          {activeSubTab === 'ntfy' && (
            <NtfyConfig
              settings={formData}
              onSettingChange={handleSettingChange}
              onTextChange={handleTextChange}
              onTest={() => handleTestService('ntfy')}
              testing={testingService === 'ntfy'}
              saving={false}
            />
          )}
          {activeSubTab === 'gotify' && (
            <GotifyConfig
              settings={formData}
              onSettingChange={handleSettingChange}
              onTextChange={handleTextChange}
              onTest={() => handleTestService('gotify')}
              testing={testingService === 'gotify'}
              saving={false}
            />
          )}
          {activeSubTab === 'pushover' && (
            <PushoverConfig
              settings={formData}
              onSettingChange={handleSettingChange}
              onTextChange={handleTextChange}
              onTest={() => handleTestService('pushover')}
              testing={testingService === 'pushover'}
              saving={false}
            />
          )}
          {activeSubTab === 'slack' && (
            <SlackConfig
              settings={formData}
              onSettingChange={handleSettingChange}
              onTextChange={handleTextChange}
              onTest={() => handleTestService('slack')}
              testing={testingService === 'slack'}
              saving={false}
            />
          )}
          {activeSubTab === 'discord' && (
            <DiscordConfig
              settings={formData}
              onSettingChange={handleSettingChange}
              onTextChange={handleTextChange}
              onTest={() => handleTestService('discord')}
              testing={testingService === 'discord'}
              saving={false}
            />
          )}
          {activeSubTab === 'matrix' && (
            <MatrixConfig
              settings={formData}
              onSettingChange={handleSettingChange}
              onTextChange={handleTextChange}
              onTest={() => handleTestService('matrix')}
              testing={testingService === 'matrix'}
              saving={false}
            />
          )}
          {activeSubTab === 'telegram' && (
            <TelegramConfig
              settings={formData}
              onSettingChange={handleSettingChange}
              onTextChange={handleTextChange}
              onTest={() => handleTestService('telegram')}
              testing={testingService === 'telegram'}
              saving={false}
            />
          )}
          {activeSubTab === 'email' && (
            <EmailConfig
              settings={formData}
              onSettingChange={handleSettingChange}
              onTextChange={handleTextChange}
              onNumberValidity={handleNumberValidity}
              onTest={() => handleTestService('email')}
              testing={testingService === 'email'}
              saving={false}
            />
          )}
        </div>

        {/* Right column: Event Notifications */}
        <div>
          <EventNotificationsCard
            settings={formData}
            onSettingChange={handleSettingChange}
            onTextChange={handleTextChange}
            onNumberValidity={handleNumberValidity}
            saving={false}
            hasEnabledService={hasAnyServiceEnabled}
          />
        </div>
      </div>
    </div>
  )
}
