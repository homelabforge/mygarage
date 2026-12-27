import { useState, useCallback, useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { Server, AlertCircle, Info, Shield, ShieldCheck, Users, AlertTriangle, Key, Wrench, Fuel, Bell, FileText, StickyNote, Camera, Archive, Smartphone } from 'lucide-react'
import { useAuth } from '@/contexts/AuthContext'
import { useSettings } from '@/contexts/SettingsContext'
import { useCanManageInstance } from '@/hooks/useCanManageInstance'
import { SECRETS_STATUS_QUERY_KEY } from '@/hooks/queries/useSecretsStatus'
import type { DashboardResponse } from '@/types/dashboard'
import type { components } from '@/types/api.generated'
import api from '@/services/api'
import { isSettingOn } from '@/utils/settingSwitch'
import { parseApiError } from '@/utils/httpErrorHandler'
import { toast } from 'sonner'
import OIDCModal from '@/components/modals/OIDCModal'
import LocalAuthModal from '@/components/modals/LocalAuthModal'
import FamilyManagementModal from '@/components/modals/FamilyManagementModal'
import ArchivedVehiclesList from '@/components/ArchivedVehiclesList'
import InstanceCountryDefaultCard from '@/components/settings/InstanceCountryDefaultCard'
import InstanceUnitDefaultsCard from '@/components/settings/InstanceUnitDefaultsCard'
import { NumberInput, Select, Toggle, useConfirm } from '../ui'
import { getActiveDecimalMark } from '@/constants/i18n'
import { parseDecimalInput } from '@/utils/decimalInput'
import { useCarriedText } from '@/hooks/useMarkCarry'
import { deviceQuickEntryFirst, rememberDeviceQuickEntryFirst } from '@/utils/quickEntryFirst'

type RawSetting = {
  key: string
  value?: string | null
}

type AuthMode = 'none' | 'local' | 'oidc'
type TwoFactorPolicy = 'off' | 'admins' | 'all'
type OIDCAdminConfig = components['schemas']['OIDCAdminConfig']
// What the admin GET returns: the PUT body plus the read-only client_secret_unreadable flag.
type OIDCAdminConfigResponse = components['schemas']['OIDCAdminConfigResponse']

const AUTH_MODES: AuthMode[] = ['none', 'local', 'oidc']

// Left out, the stored Callback URL stays as it is. Re-sending it would put an
// old pin through today's rule and fail a switch over an unrelated field. The
// GET-only client_secret_unreadable flag isn't part of the PUT body either.
function ssoPayload(config: OIDCAdminConfigResponse, enabled: boolean): Omit<OIDCAdminConfig, 'redirect_uri'> {
  const { redirect_uri: _pin, client_secret_unreadable: _unreadable, ...sso } = config
  return { ...sso, enabled }
}

/**
 * Settings > System: what applies to the whole instance, for admins, plus the
 * few cards that are each person's own (mobile quick entry, fuel defaults,
 * archived vehicles). Units, time format, language and currency live in Quick
 * Settings (`components/shell/QuickSettingsDrawer.tsx`).
 *
 * Every instance setting is admin-only on the server, so a non-admin is shown
 * none of them and the tab asks for none of them: they used to get the whole
 * tab, with the timezone reading UTC and switches that looked saved and never
 * were. With auth off there is one user and no admin, so everything shows.
 */
export default function SettingsSystemTab() {
  const { t } = useTranslation('settings')
  const confirm = useConfirm()
  const { isAuthenticated, isAdmin, user: currentUser, refreshUser } = useAuth()
  const canManageInstance = useCanManageInstance()
  const { triggerSave, registerSaveHandler, unregisterSaveHandler } = useSettings()
  const [formData, setFormData] = useState({
    timezone: 'UTC',
    family_friends_enabled: 'false',
  })
  // Saved on their own, never by the auto-save: switching modes and the SSO
  // modal each have a button, because a stray click here can lock people out.
  const [savedAuthMode, setSavedAuthMode] = useState<AuthMode>('none')
  const [twoFactorPolicy, setTwoFactorPolicy] = useState<TwoFactorPolicy>('off')
  const [twoFactorPolicySaving, setTwoFactorPolicySaving] = useState(false)
  const [viewedMode, setViewedMode] = useState<AuthMode | null>(null)
  const [switchingMode, setSwitchingMode] = useState(false)
  const [oidcConfig, setOidcConfig] = useState<OIDCAdminConfigResponse | null>(null)
  const shownMode: AuthMode = viewedMode ?? savedAuthMode
  // One way into Family Management at a time. The Local panel's button only shows
  // while the Family Management card is hidden, so with sign-in off it's still the way in.
  const familyCardShown = isAdmin && (savedAuthMode === 'local' || savedAuthMode === 'oidc')
  const [loadedFormData, setLoadedFormData] = useState<typeof formData | null>(null)
  // The server's own default zone, known only when the page loaded with no zone
  // stored (the zone in effect then IS the default). With a stored zone it
  // stays null, so the option can't name the stored zone as the default.
  const [serverDefaultZone, setServerDefaultZone] = useState<string | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [authenticatorDetected, setAuthenticatorDetected] = useState<boolean | null>(null)
  // null until /auth/users/count answers, and if it never does. The confirms read
  // unknown as "accounts exist", so nobody gets told to register on a full instance.
  const [authEverEnabled, setAuthEverEnabled] = useState<boolean | null>(null)
  const [dashboardStats, setDashboardStats] = useState<DashboardResponse | null>(null)

  // Modal state
  const [showFamilyManagement, setShowFamilyManagement] = useState(false)
  const [showOIDCModal, setShowOIDCModal] = useState(false)
  const [showAccountSecurity, setShowAccountSecurity] = useState(false)

  // Admin-only, so a role change hides it with its text still here.
  const [autoArchiveDays, setAutoArchiveDays] = useCarriedText('0')
  const [autoArchiveSaving, setAutoArchiveSaving] = useState(false)

  // Mobile experience state
  const [mobileQuickEntry, setMobileQuickEntry] = useState(() =>
    currentUser ? (currentUser.mobile_quick_entry_enabled ?? true) : deviceQuickEntryFirst(),
  )
  const [mobileQuickEntrySaving, setMobileQuickEntrySaving] = useState(false)

  // Fuel-tracking form defaults (issue #69)
  const [defaultPaymentMethod, setDefaultPaymentMethod] = useState<string>('')
  const [defaultTripType, setDefaultTripType] = useState<string>('')
  const [fuelDefaultsSaving, setFuelDefaultsSaving] = useState(false)

  // Common timezones
  const timezones = [
    'UTC',
    'America/New_York',
    'America/Chicago',
    'America/Denver',
    'America/Los_Angeles',
    'America/Phoenix',
    'America/Anchorage',
    'America/Juneau',
    'Pacific/Honolulu',
    'America/Sao_Paulo',
    'America/Bahia',
    'America/Fortaleza',
    'America/Recife',
    'America/Belem',
    'America/Manaus',
    'America/Cuiaba',
    'America/Campo_Grande',
    'America/Porto_Velho',
    'America/Boa_Vista',
    'America/Rio_Branco',
    'America/Noronha',
    'Europe/London',
    'Europe/Paris',
    'Europe/Berlin',
    'Europe/Rome',
    'Europe/Madrid',
    'Europe/Moscow',
    'Asia/Tokyo',
    'Asia/Shanghai',
    'Asia/Dubai',
    'Australia/Sydney',
    'Australia/Melbourne',
    'Pacific/Auckland',
  ]

  // The SSO config, from its admin endpoint (the secret comes back as "********").
  // Its own callback so the modal's onSaved can re-read just this.
  const loadOidcConfig = useCallback(async (): Promise<OIDCAdminConfigResponse | null> => {
    try {
      const response = await api.get('/auth/oidc/config/admin')
      const config = response.data as OIDCAdminConfigResponse
      setOidcConfig(config)
      return config
    } catch {
      setOidcConfig(null)
      return null
    }
  }, [])

  // The modal saves on its own button, outside the tab's auto-save, and it can
  // re-enter the client secret, so the secrets banner reads again too.
  const queryClient = useQueryClient()
  const handleOidcSaved = useCallback(async (): Promise<void> => {
    void queryClient.invalidateQueries({ queryKey: SECRETS_STATUS_QUERY_KEY })
    await loadOidcConfig()
  }, [loadOidcConfig, queryClient])

  // Load settings. Returns what it read, so a mode switch can tell what landed.
  const loadSettings = useCallback(async (): Promise<{ mode: AuthMode; oidc: OIDCAdminConfigResponse | null } | null> => {
    try {
      const response = await api.get('/settings')
      const data = response.data

      const settingsMap: Record<string, string> = {}
      data.settings.forEach((s: RawSetting) => {
        settingsMap[s.key] = s.value || ''
      })

      const newFormData = {
        // '' is "Server default". Seeding the zone in effect here saved it on
        // the next save and froze the env/container fallback into the setting.
        timezone: settingsMap.timezone || '',
        family_friends_enabled: settingsMap.family_friends_enabled || 'false',
      }
      setFormData(newFormData)
      setLoadedFormData(newFormData)
      // A mode switch re-reads, so a failed read before this one can't keep its error up.
      setLoadFailed(false)
      setServerDefaultZone(settingsMap.timezone ? null : settingsMap.effective_timezone || null)

      const mode: AuthMode = AUTH_MODES.includes(settingsMap.auth_mode as AuthMode)
        ? (settingsMap.auth_mode as AuthMode)
        : 'none'
      setSavedAuthMode(mode)
      setTwoFactorPolicy(
        settingsMap.two_factor_policy === 'admins' || settingsMap.two_factor_policy === 'all'
          ? settingsMap.two_factor_policy
          : 'off',
      )
      const oidc = await loadOidcConfig()

      setAutoArchiveDays(settingsMap.auto_archive_inactive_days || '0')

      // Anyone registered means auth has been on at some point
      try {
        const countResponse = await api.get('/auth/users/count')
        const countData = countResponse.data
        setAuthEverEnabled(countData.has_users === true)
      } catch {
        setAuthEverEnabled(null)
      }
      return { mode, oidc }
    } catch {
      setLoadFailed(true)
      return null
    }
  }, [loadOidcConfig, setAutoArchiveDays])

  useEffect(() => {
    // Every key it reads is admin-only on the server.
    if (canManageInstance) void loadSettings()
  }, [loadSettings, canManageInstance])

  // Load user's preferences
  useEffect(() => {
    if (currentUser) {
      setMobileQuickEntry(currentUser.mobile_quick_entry_enabled ?? true)
      setDefaultPaymentMethod(currentUser.default_payment_method ?? '')
      setDefaultTripType(currentUser.default_trip_type ?? '')
    }
  }, [currentUser])

  // Load dashboard stats
  useEffect(() => {
    const loadDashboardStats = async () => {
      try {
        const response = await api.get('/dashboard')
        setDashboardStats(response.data)
      } catch {
        // Removed console.error
      }
    }
    loadDashboardStats()
  }, [])

  // Detect reverse proxy authenticators (shown on the admin-only auth card)
  useEffect(() => {
    if (!canManageInstance) return
    const detectAuthenticator = async () => {
      try {
        const response = await api.get('/health')
        setAuthenticatorDetected(response.data.authenticator_detected || false)
      } catch {
        setAuthenticatorDetected(false)
      }
    }

    detectAuthenticator()
  }, [canManageInstance])

  // The auto-save: the timezone and the Family & Friends switch. The sign-in
  // mode and the SSO config each save from their own button.
  const handleSave = useCallback(async () => {
    // Nothing loaded (or the load failed): the form holds hard-coded defaults,
    // and saving them would overwrite the real settings.
    if (loadedFormData === null) return

    // Only the keys the user changed. Posting every key rewrote auth_mode and
    // the rest on each save, and froze whatever the form had seeded.
    const changed: Record<string, string> = {}
    for (const [key, value] of Object.entries(formData) as Array<[keyof typeof formData, string]>) {
      if (value !== loadedFormData[key]) {
        changed[key] = value
      }
    }

    if (Object.keys(changed).length > 0) {
      await api.post('/settings/batch', { settings: changed })
    }
    // What's saved is the new baseline for the next diff. The Settings page
    // re-reads public settings after every save, a new zone included, before
    // the save reports done.
    setLoadedFormData(formData)
  }, [formData, loadedFormData])

  const saveAutoArchiveDays = async () => {
    // Blank means off, as before. Anything else has to be a whole number of
    // days, read in the user's language, or it's refused rather than guessed at.
    const parsed = parseDecimalInput(autoArchiveDays, getActiveDecimalMark())
    const days = parsed.kind === 'empty' ? 0 : parsed.kind === 'value' ? parsed.value : Number.NaN
    if (!Number.isInteger(days) || days < 0) {
      toast.error(t('archive.autoArchiveInvalid'))
      return
    }
    setAutoArchiveSaving(true)
    try {
      const value = String(days)
      setAutoArchiveDays(value)
      await api.post('/settings/batch', {
        settings: { auto_archive_inactive_days: value },
      })
      toast.success(t('archive.autoArchiveSaved'))
    } catch {
      toast.error(t('archive.autoArchiveError'))
    } finally {
      setAutoArchiveSaving(false)
    }
  }

  const handleMobileQuickEntryChange = async (enabled: boolean) => {
    if (!currentUser) {
      if (rememberDeviceQuickEntryFirst(enabled)) {
        setMobileQuickEntry(enabled)
        toast.success(t('preferences.mobileSaved'))
      } else {
        toast.error(t('preferences.mobileError'))
      }
      return
    }
    setMobileQuickEntrySaving(true)
    setMobileQuickEntry(enabled)

    try {
      await api.put('/auth/me', { mobile_quick_entry_enabled: enabled })
      await refreshUser()
      toast.success(t('preferences.mobileSaved'))
    } catch {
      toast.error(t('preferences.mobileError'))
      setMobileQuickEntry(currentUser?.mobile_quick_entry_enabled ?? true)
    } finally {
      setMobileQuickEntrySaving(false)
    }
  }

  const switchAuthMode = async (target: AuthMode): Promise<void> => {
    const from = savedAuthMode
    // Only a switch into or out of SSO touches the SSO config, so only those need it.
    if ((target === 'oidc' || from === 'oidc') && !oidcConfig) return
    const provider = oidcConfig?.provider_name || 'SSO'
    const message =
      target === 'none'
        ? t('auth.confirmNone')
        : target === 'local'
          ? authEverEnabled === false
            ? t('auth.confirmLocalFirstUser')
            : t('auth.confirmLocal')
          : authEverEnabled === false
            ? t('auth.confirmOidcFirstUser', { provider })
            : t('auth.confirmOidc', { provider })
    if (!(await confirm({ message, confirmLabel: t('common:continue'), tone: 'default' }))) return

    // Whether this switch is the one turning SSO on, so a failed mode write can undo it.
    // Set before the PUT, since a lost reply can still have committed. The re-read decides.
    let turningSsoOn = false
    // The server's reason when it refused the switch, e.g. no admin has a password.
    let refusal: string | null = null
    setSwitchingMode(true)
    try {
      // Into SSO: turn OIDC on before the mode, or the mode points at nothing.
      // Out of SSO: the mode goes first, so a failure can't leave SSO mode with SSO off.
      if (target === 'oidc' && oidcConfig) {
        turningSsoOn = !oidcConfig.enabled
        await api.put('/auth/oidc/config/admin', ssoPayload(oidcConfig, true))
      }
      await api.post('/settings/batch', { settings: { auth_mode: target } })
      // Leaving SSO makes the server turn OIDC off in the mode-change
      // transaction. A follow-up write would fail: that save signs this
      // browser out and invalidates its CSRF token.
    } catch (err) {
      // The re-read below says what actually landed. A 409 also says why.
      const parsed = parseApiError(err)
      if (parsed.status === 409 && parsed.detail) refusal = parsed.detail
    }
    // The server is the truth now, success or not: a write can commit and its
    // reply still get lost. AuthContext first, so a 401 redirects before the card re-reads.
    setViewedMode(null)
    await refreshUser()
    const now = await loadSettings()
    // SSO went on but the mode didn't, so the sign-in page would offer SSO anyway.
    // Turn it back off from the fresh config, not the one this click started with.
    // A dropped mode write that commits after this re-read can't strand SSO mode with
    // SSO off anymore: the server refuses whichever of the two writes lands second.
    let ssoLeftOn = false
    if (turningSsoOn && now !== null && now.mode !== 'oidc' && now.oidc?.enabled) {
      try {
        await api.put('/auth/oidc/config/admin', ssoPayload(now.oidc, false))
      } catch {
        ssoLeftOn = true
      }
      await loadOidcConfig()
    }
    setSwitchingMode(false)
    // Turning sign-in on from none: this browser has no session in the new mode, so
    // /settings 401s and the page is off to /login. A real failure still shows the error box.
    if (now === null && from === 'none' && target !== 'none') return
    if (ssoLeftOn) toast.error(t('auth.ssoLeftOn'))
    else if (now?.mode !== target) toast.error(refusal ?? t('auth.switchFailed'))
    else if (target !== 'oidc' && now.oidc?.enabled) toast.warning(t('auth.ssoStillOn'))
    else toast.success(t('auth.switched'))
  }

  const saveTwoFactorPolicy = async (next: TwoFactorPolicy): Promise<void> => {
    if (next === twoFactorPolicy) return
    if (!(await confirm({ message: t('twoFactorPolicy.confirm'), confirmLabel: t('common:continue'), tone: 'default' }))) return
    setTwoFactorPolicySaving(true)
    try {
      await api.post('/settings/batch', { settings: { two_factor_policy: next } })
    } catch {
      toast.error(t('twoFactorPolicy.saveFailed'))
      await loadSettings()
      return
    } finally {
      setTwoFactorPolicySaving(false)
    }
    setTwoFactorPolicy(next)
    toast.success(t('twoFactorPolicy.saved'))
    // Outside the try: the save already landed, so nothing after it can be its failure.
    // If the caller's own session no longer satisfies the new policy, this
    // refresh receives the 401 and sends them to enroll at the sign-in page.
    await refreshUser()
  }

  const oidcReady = Boolean(oidcConfig?.issuer_url && oidcConfig?.client_id)
  // Going into or out of SSO writes the SSO config, so those switches wait for it.
  // None to local and back doesn't, so a failed config read can't block turning sign-in off.
  const needsOidcConfig = shownMode === 'oidc' || savedAuthMode === 'oidc'

  const modeLabel = (mode: AuthMode): string =>
    mode === 'none' ? t('auth.none') : mode === 'local' ? t('auth.local') : t('auth.oidc')

  // Register save handler
  useEffect(() => {
    registerSaveHandler('system', handleSave)
    return () => unregisterSaveHandler('system')
  }, [handleSave, registerSaveHandler, unregisterSaveHandler])

  // Auto-save when form data changes (after initial load)
  useEffect(() => {
    if (!loadedFormData) return // Nothing loaded yet

    if (JSON.stringify(formData) !== JSON.stringify(loadedFormData)) {
      triggerSave()
    }
  }, [formData, loadedFormData, triggerSave])

  return (
    <div className="space-y-6">
      {/* Garage-wide Statistics */}
      {dashboardStats && dashboardStats.total_vehicles > 0 && (
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
          <StatCard
            icon={<Wrench className="w-5 h-5" />}
            label={t('stats.serviceRecords')}
            value={dashboardStats.total_service_records}
            color="text-(--accent-fg)"
          />
          <StatCard
            icon={<Fuel className="w-5 h-5" />}
            label={t('stats.fuelRecords')}
            value={dashboardStats.total_fuel_records}
            color="text-(--accent-fg)"
          />
          <StatCard
            icon={<Bell className="w-5 h-5" />}
            label={t('stats.maintenanceItems')}
            value={dashboardStats.total_maintenance_items}
            color="text-warning"
          />
          <StatCard
            icon={<FileText className="w-5 h-5" />}
            label={t('stats.documents')}
            value={dashboardStats.total_documents}
            color="text-(--accent-fg)"
          />
          <StatCard
            icon={<StickyNote className="w-5 h-5" />}
            label={t('stats.notes')}
            value={dashboardStats.total_notes}
            color="text-(--accent-fg)"
          />
          <StatCard
            icon={<Camera className="w-5 h-5" />}
            label={t('stats.photos')}
            value={dashboardStats.total_photos}
            color="text-(--accent-fg)"
          />
        </div>
      )}

      {/* Every signed-in person can manage their own password, email, factor
          and sessions. The admin's Family Management card is not required. */}
      {isAuthenticated && (
        <div className="bg-garage-surface rounded-lg border border-garage-border p-6">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-start gap-3">
              <ShieldCheck className="w-6 h-6 text-(--accent-fg) mt-1" />
              <div>
                <h2 className="text-xl font-semibold text-garage-text">
                  {t('accountSecurity.title')}
                </h2>
                <p className="mt-1 text-sm text-garage-text-muted">
                  {t('accountSecurity.description')}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setShowAccountSecurity(true)}
              className="rounded-lg border border-garage-border px-4 py-2 text-sm font-medium text-garage-text hover:bg-garage-surface-light transition-colors"
            >
              {t('accountSecurity.open')}
            </button>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
      {/* Left Column */}
      <div className="space-y-6">
      {/* System Configuration Section */}
      {canManageInstance && (
      <div className="bg-garage-surface rounded-lg border border-garage-border p-6 space-y-6">
        {/* Header */}
        <div className="flex items-start gap-3">
          <Server className="w-6 h-6 text-(--accent-fg) mt-1" />
          <div className="flex-1">
            <h2 className="text-xl font-semibold text-garage-text mb-2">
              {t('systemConfig.title')}
            </h2>
            <p className="text-sm text-garage-text-muted">
              {t('systemConfig.description')}
            </p>
          </div>
        </div>

        {/* Timezone Setting */}
        <div>
          <label htmlFor="timezone" className="block text-sm font-medium text-garage-text mb-2">
            {t('timezone.label')}
          </label>
          <Select
            id="timezone"
            value={formData.timezone}
            onChange={(e) => setFormData({ ...formData, timezone: e.target.value })}
            className="md:w-96"
            options={[
              {
                value: '',
                label: serverDefaultZone
                  ? t('timezone.serverDefaultZone', { zone: serverDefaultZone })
                  : t('timezone.serverDefault'),
              },
              ...(formData.timezone === '' || timezones.includes(formData.timezone)
                ? timezones
                : [formData.timezone, ...timezones]
              ).map((tz) => ({ value: tz, label: tz })),
            ]}
          />
          <p className="mt-2 text-sm text-garage-text-muted">
            {t('timezone.description')}
          </p>
        </div>

        {/* Garage sections */}
        <div>
          <h3 className="text-sm font-medium text-garage-text mb-1">
            {t('garageSections.title')}
          </h3>
          <p className="mb-3 text-sm text-garage-text-muted">
            {t('garageSections.description')}
          </p>
          <div className="space-y-4">
            <div>
              <Toggle
                id="family_friends_enabled"
                label={t('garageSections.familyFriends')}
                checked={isSettingOn(formData.family_friends_enabled)}
                onChange={(next) =>
                  setFormData({
                    ...formData,
                    family_friends_enabled: next ? 'true' : 'false',
                  })
                }
              />
              <p className="mt-1 text-sm text-garage-text-muted">
                {t('garageSections.familyFriendsDesc')}
              </p>
            </div>
          </div>
        </div>

        {/* The instance default an admin sets for everyone who has not
            chosen. Each person's own units are in Quick Settings. */}
        <InstanceUnitDefaultsCard />

        {/* The country whose national defaults (inspection cadence, pump
            names, tax types) apply to everyone who has not chosen one. */}
        <InstanceCountryDefaultCard />

        <div>
          <label className="block text-sm font-medium text-garage-text mb-2">
            {t('archive.autoArchiveLabel')}
          </label>
          <div className="flex gap-3 items-end">
            <div className="flex-1">
              <label htmlFor="auto-archive-days" className="block text-xs text-garage-text-muted mb-1">
                {t('archive.autoArchiveDays')}
              </label>
              <NumberInput
                id="auto-archive-days"
                value={autoArchiveDays}
                onChange={(e) => setAutoArchiveDays(e.target.value)}
                onBlur={() => void saveAutoArchiveDays()}
                disabled={autoArchiveSaving}
              />
            </div>
          </div>
          <p className="mt-2 text-sm text-garage-text-muted">
            {t('archive.autoArchiveDescription')}
          </p>
        </div>

        {loadFailed && (
          <div className="p-4 rounded-lg border flex items-start gap-2 bg-danger-500/10 border-danger-500 text-danger-500">
            <AlertCircle className="w-5 h-5 flex-shrink-0 mt-0.5" />
            <div className="flex-1">{t('common:errors.generic')}</div>
          </div>
        )}
      </div>
      )}

      {/* Mobile Experience Card. With sign-in off there's no account, so the
          setting is this device's own. */}
      <div className="bg-garage-surface rounded-lg border border-garage-border p-6 space-y-4">
        <div className="flex items-start gap-3">
          <Smartphone className="w-6 h-6 text-(--accent-fg) mt-1" />
          <div className="flex-1">
            <h2 className="text-xl font-semibold text-garage-text mb-1">{t('mobile.title')}</h2>
            <p className="text-sm text-garage-text-muted">
              {t('mobile.description')}
            </p>
          </div>
        </div>

        <div>
          <Toggle
            label={t('mobile.quickEntry')}
            checked={mobileQuickEntry}
            onChange={handleMobileQuickEntryChange}
            disabled={mobileQuickEntrySaving}
          />
          <p className="mt-1 text-sm text-garage-text-muted">
            {currentUser ? t('mobile.quickEntryDescription') : t('mobile.quickEntryDeviceDescription')}
          </p>
        </div>
      </div>

      {/* Fuel Tracking Defaults Card (issue #69) */}
      {isAuthenticated && (
        <div className="bg-garage-surface rounded-lg border border-garage-border p-6 space-y-4">
          <div className="flex items-start gap-3">
            <Fuel className="w-6 h-6 text-(--accent-fg) mt-1" />
            <div className="flex-1">
              <h2 className="text-xl font-semibold text-garage-text mb-1">
                {t('fuel.title')}
              </h2>
              <p className="text-sm text-garage-text-muted">
                {t('fuel.description')}
              </p>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div>
              <label htmlFor="default_payment_method" className="block text-sm font-medium text-garage-text mb-1">
                {t('fuel.defaultPaymentMethod')}
              </label>
              <Select
                id="default_payment_method"
                value={defaultPaymentMethod}
                onChange={async (e) => {
                  const value = e.target.value
                  setDefaultPaymentMethod(value)
                  setFuelDefaultsSaving(true)
                  try {
                    await api.put('/auth/me', {
                      default_payment_method: value === '' ? null : value,
                    })
                    await refreshUser()
                    toast.success(t('fuel.defaultsSaved'))
                  } catch {
                    toast.error(t('fuel.defaultsError'))
                    setDefaultPaymentMethod(currentUser?.default_payment_method ?? '')
                  } finally {
                    setFuelDefaultsSaving(false)
                  }
                }}
                disabled={fuelDefaultsSaving}
                placeholder="—"
                options={[
                  { value: 'cash', label: t('forms:fuel.paymentMethods.cash') },
                  { value: 'credit', label: t('forms:fuel.paymentMethods.credit') },
                  { value: 'debit', label: t('forms:fuel.paymentMethods.debit') },
                  { value: 'fleet_card', label: t('forms:fuel.paymentMethods.fleet_card') },
                  { value: 'app', label: t('forms:fuel.paymentMethods.app') },
                  { value: 'other', label: t('forms:fuel.paymentMethods.other') },
                ]}
              />
            </div>

            <div>
              <label htmlFor="default_trip_type" className="block text-sm font-medium text-garage-text mb-1">
                {t('fuel.defaultTripType')}
              </label>
              <Select
                id="default_trip_type"
                value={defaultTripType}
                onChange={async (e) => {
                  const value = e.target.value
                  setDefaultTripType(value)
                  setFuelDefaultsSaving(true)
                  try {
                    await api.put('/auth/me', {
                      default_trip_type: value === '' ? null : value,
                    })
                    await refreshUser()
                    toast.success(t('fuel.defaultsSaved'))
                  } catch {
                    toast.error(t('fuel.defaultsError'))
                    setDefaultTripType(currentUser?.default_trip_type ?? '')
                  } finally {
                    setFuelDefaultsSaving(false)
                  }
                }}
                disabled={fuelDefaultsSaving}
                placeholder="—"
                options={[
                  { value: 'private', label: t('forms:fuel.tripTypes.private') },
                  { value: 'business', label: t('forms:fuel.tripTypes.business') },
                  { value: 'commute', label: t('forms:fuel.tripTypes.commute') },
                  { value: 'other', label: t('forms:fuel.tripTypes.other') },
                ]}
              />
            </div>
          </div>
        </div>
      )}

      {/* Family Management Card */}
      {familyCardShown && (
        <div className="bg-garage-surface rounded-lg border border-garage-border p-6 space-y-6">
          <div className="flex items-start gap-3">
            <Users className="w-6 h-6 text-(--accent-fg) mt-1" />
            <div className="flex-1">
              <h2 className="text-xl font-semibold text-garage-text mb-2">
                {t('family.title')}
              </h2>
              <p className="text-sm text-garage-text-muted">
                {t('family.description')}
              </p>
            </div>
          </div>
          <button
            onClick={() => setShowFamilyManagement(true)}
            className="w-full px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors font-medium"
          >
            {t('family.manage')}
          </button>
        </div>
      )}

      </div>

      {/* Right Column */}
      <div className="space-y-6">
      {/* Authentication Mode Card - Separate Section */}
      {canManageInstance && (
      <div className="bg-garage-surface rounded-lg border border-garage-border overflow-hidden">
        {/* Header */}
        <div className="p-6 pb-0">
          <div className="flex items-start gap-3 mb-4">
            <Shield className="w-6 h-6 text-(--accent-fg) mt-1" />
            <div className="flex-1">
              <h2 className="text-xl font-semibold text-garage-text mb-2">
                {t('auth.title')}
              </h2>
              <p className="text-sm text-garage-text-muted">
                {t('auth.description')}
              </p>
              <p className="text-xs text-garage-text-muted mt-2">{t('auth.appliesImmediately')}</p>
            </div>
          </div>

          {/* The tabs only pick a panel. Switching is the button inside it. */}
          <div className="flex border-b border-garage-border -mx-6 px-6">
            {AUTH_MODES.map((mode) => (
              <button
                key={mode}
                onClick={() => setViewedMode(mode)}
                className={`px-6 py-4 font-medium transition-colors whitespace-nowrap border-b-2 ${
                  shownMode === mode
                    ? 'border-primary text-(--accent-fg)'
                    : 'border-transparent text-garage-text-muted hover:text-garage-text hover:border-garage-border'
                }`}
              >
                {modeLabel(mode)}
                {savedAuthMode === mode && (
                  <span className="ml-2 text-xs font-normal text-garage-text-muted">{t('auth.current')}</span>
                )}
              </button>
            ))}
          </div>
        </div>

        {/* Tab Content */}
        <div className="p-6 min-h-[200px]">
          {/* None Mode Content */}
          {shownMode === 'none' && (
            <div className="space-y-4">
              {authenticatorDetected === true ? (
                <div className="p-4 bg-primary/10 border border-primary/30 rounded-lg">
                  <div className="flex items-start gap-3">
                    <Info className="w-5 h-5 text-(--accent-fg) flex-shrink-0 mt-0.5" />
                    <div className="text-sm text-garage-text">
                      <strong className="font-semibold">{t('auth.noneDetected')}</strong>
                      <p className="mt-1">
                        {t('auth.noneDetectedDescription')}
                      </p>
                    </div>
                  </div>
                </div>
              ) : authenticatorDetected === false ? (
                <div className="p-4 bg-warning-500/10 border border-warning-500/30 rounded-lg">
                  <div className="flex items-start gap-3">
                    <AlertTriangle className="w-5 h-5 text-warning-500 flex-shrink-0 mt-0.5" />
                    <div className="text-sm text-garage-text">
                      <strong className="font-semibold text-warning-500">{t('auth.noneWarning')}</strong>
                      <p className="mt-1">
                        {t('auth.noneWarningDescription')}
                      </p>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="p-4 bg-garage-bg border border-garage-border rounded-lg text-center">
                  <p className="text-sm text-garage-text-muted">{t('auth.checking')}</p>
                </div>
              )}
            </div>
          )}

          {/* Local Mode Content */}
          {shownMode === 'local' && (
            <div className="space-y-4">
              <div className="p-4 bg-primary/10 border border-primary/30 rounded-lg">
                <div className="flex items-start gap-3">
                  <Key className="w-5 h-5 text-(--accent-fg) flex-shrink-0 mt-0.5" />
                  <div className="flex-1">
                    <strong className="text-sm font-semibold text-garage-text">{t('auth.localTitle')}</strong>
                    <p className="mt-1 text-sm text-garage-text">
                      {/* Unknown gets the plain description: it claims nothing either way. */}
                      {authEverEnabled === true
                        ? t('auth.localConfigured')
                        : t('auth.localDescription')}
                    </p>
                    {!familyCardShown && (
                      <button
                        onClick={() => setShowFamilyManagement(true)}
                        className="mt-3 inline-flex items-center gap-2 px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors text-sm font-medium"
                      >
                        {t('auth.manageAuth')}
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* OIDC Mode Content */}
          {shownMode === 'oidc' && (
            <div className="space-y-4">
              <div className="p-4 bg-primary/10 border border-primary/30 rounded-lg">
                <div className="flex items-start gap-3">
                  <Shield className="w-5 h-5 text-(--accent-fg) flex-shrink-0 mt-0.5" />
                  <div className="flex-1">
                    <strong className="text-sm font-semibold text-garage-text">{t('auth.oidcTitle')}</strong>
                    <p className="mt-1 text-sm text-garage-text">
                      {oidcConfig?.issuer_url
                        ? t('auth.oidcConfigured', { provider: oidcConfig.provider_name || 'OIDC provider' })
                        : t('auth.oidcDescription')}
                    </p>
                    <button
                      onClick={() => setShowOIDCModal(true)}
                      disabled={oidcConfig === null}
                      className="mt-3 inline-flex items-center gap-2 px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors text-sm font-medium disabled:opacity-50"
                    >
                      {t('auth.configureOIDC')}
                    </button>
                  </div>
                </div>
              </div>
            </div>
          )}

          {shownMode !== savedAuthMode && (
            <div className="mt-4 space-y-2">
              {shownMode === 'oidc' && oidcConfig !== null && !oidcReady && (
                <p className="text-xs text-garage-text-muted">{t('auth.oidcNotReady')}</p>
              )}
              {/* Until /settings loads, the saved mode is only a placeholder. */}
              <button
                onClick={() => void switchAuthMode(shownMode)}
                disabled={
                  switchingMode ||
                  loadedFormData === null ||
                  (needsOidcConfig && oidcConfig === null) ||
                  (shownMode === 'oidc' && !oidcReady)
                }
                className="inline-flex items-center gap-2 px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors text-sm font-medium disabled:opacity-50"
              >
                {shownMode === 'none'
                  ? t('auth.switchToNone')
                  : shownMode === 'local'
                    ? t('auth.switchToLocal')
                    : t('auth.switchToOidc')}
              </button>
            </div>
          )}
        </div>
      </div>
      )}

      {canManageInstance && savedAuthMode !== 'none' && (
        <div className="bg-garage-surface rounded-lg border border-garage-border p-6 space-y-4">
          <div className="flex items-start gap-3">
            <Shield className="w-6 h-6 text-(--accent-fg) mt-1" />
            <div className="flex-1">
              <h2 className="text-xl font-semibold text-garage-text mb-2">
                {t('twoFactorPolicy.title')}
              </h2>
              <p className="text-sm text-garage-text-muted">
                {t('twoFactorPolicy.description')}
              </p>
            </div>
          </div>
          {/* Two switches over the one stored policy. Everyone includes the
              admins, so while it's on the admins switch shows on and stays put. */}
          <div className="space-y-4">
            <div>
              <Toggle
                id="two-factor-require-admins"
                label={t('twoFactorPolicy.requireAdmins')}
                checked={twoFactorPolicy !== 'off'}
                onChange={(next) => void saveTwoFactorPolicy(next ? 'admins' : 'off')}
                disabled={twoFactorPolicySaving || loadedFormData === null || twoFactorPolicy === 'all'}
              />
              <p className="mt-1 text-sm text-garage-text-muted">
                {t('twoFactorPolicy.requireAdminsDesc')}
              </p>
            </div>
            <div>
              <Toggle
                id="two-factor-require-everyone"
                label={t('twoFactorPolicy.requireEveryone')}
                checked={twoFactorPolicy === 'all'}
                onChange={(next) => void saveTwoFactorPolicy(next ? 'all' : 'admins')}
                disabled={twoFactorPolicySaving || loadedFormData === null}
              />
              <p className="mt-1 text-sm text-garage-text-muted">
                {t('twoFactorPolicy.requireEveryoneDesc')}
              </p>
            </div>
            <p className="text-xs text-garage-text-muted">{t('twoFactorPolicy.hint')}</p>
          </div>
        </div>
      )}

      {/* Archive Management Card */}
      <div className="bg-garage-surface rounded-lg border border-garage-border p-6 space-y-6">
        {/* Header */}
        <div className="flex items-start gap-3">
          <Archive className="w-6 h-6 text-(--accent-fg) mt-1" />
          <div className="flex-1">
            <h2 className="text-xl font-semibold text-garage-text mb-2">
              {t('archive.title')}
            </h2>
            <p className="text-sm text-garage-text-muted">
              {t('archive.description')}
            </p>
          </div>
        </div>

        {/* Archived Vehicles List */}
        <ArchivedVehiclesList />
      </div>
      </div>
      </div>

      {/* Family Management Modal */}
      <FamilyManagementModal
        isOpen={showFamilyManagement}
        onClose={() => setShowFamilyManagement(false)}
      />
      <LocalAuthModal
        isOpen={showAccountSecurity}
        onClose={() => setShowAccountSecurity(false)}
        authEverEnabled={isAuthenticated}
        userCount={0}
        users={[]}
        onShowUserManagement={() => {}}
        onShowAddUser={() => {}}
        selfService
        title={t('accountSecurity.title')}
      />

      {/* OIDC Modal */}
      {oidcConfig && (
        <OIDCModal
          isOpen={showOIDCModal}
          onClose={() => setShowOIDCModal(false)}
          config={oidcConfig}
          onSaved={handleOidcSaved}
        />
      )}
    </div>
  )
}

interface StatCardProps {
  icon: React.ReactNode
  label: string
  value: number
  color: string
}

function StatCard({ icon, label, value, color }: StatCardProps) {
  return (
    <div className="bg-garage-surface border border-garage-border rounded-lg p-4">
      <div className="flex items-center justify-between mb-2">
        <div className={`${color}`}>{icon}</div>
      </div>
      <div className="text-2xl font-bold text-garage-text mb-1">{value}</div>
      <div className="text-sm text-garage-text-muted">{label}</div>
    </div>
  )
}
