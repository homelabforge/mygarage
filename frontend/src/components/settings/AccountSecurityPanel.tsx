import { useEffect, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { QRCodeSVG } from 'qrcode.react'
import {
  AlertCircle,
  CheckCircle,
  Copy,
  KeyRound,
  Loader,
  Mail,
  MonitorSmartphone,
  ShieldCheck,
} from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { useAuth } from '@/contexts/AuthContext'
import { SECRETS_STATUS_QUERY_KEY } from '@/hooks/queries/useSecretsStatus'
import api from '@/services/api'
import { getActionErrorMessage } from '@/utils/httpErrorHandler'

export interface TwoFactorStatus {
  available: boolean
  enabled: boolean
  required: boolean
  recovery_codes_remaining: number
}

interface SetupData {
  secret: string
  otpauth_uri: string
}

interface Props {
  status: TwoFactorStatus | null
  onStatusChanged: () => Promise<void> | void
}

type Message = { type: 'success' | 'error'; text: string } | null

export default function AccountSecurityPanel({ status, onStatusChanged }: Props) {
  const { t } = useTranslation('settings')
  const { user, applySaved } = useAuth()
  const queryClient = useQueryClient()

  const [email, setEmail] = useState(user?.email ?? '')
  const [emailPassword, setEmailPassword] = useState('')
  const [emailCode, setEmailCode] = useState('')
  const [emailBusy, setEmailBusy] = useState(false)
  const [emailMessage, setEmailMessage] = useState<Message>(null)

  const [enablePassword, setEnablePassword] = useState('')
  const [setup, setSetup] = useState<SetupData | null>(null)
  const [setupCode, setSetupCode] = useState('')
  const [twoFactorBusy, setTwoFactorBusy] = useState(false)
  const [twoFactorMessage, setTwoFactorMessage] = useState<Message>(null)
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([])
  const [manageAction, setManageAction] = useState<'disable' | 'regenerate' | null>(null)
  const [managePassword, setManagePassword] = useState('')
  const [manageCode, setManageCode] = useState('')

  const [sessionsBusy, setSessionsBusy] = useState(false)
  const [sessionsMessage, setSessionsMessage] = useState<Message>(null)

  useEffect(() => {
    setEmail(user?.email ?? '')
  }, [user?.email])

  if (!user) return null

  const copyText = (text: string) => {
    void navigator.clipboard?.writeText(text)
  }

  const updateEmail = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setEmailMessage(null)
    setEmailBusy(true)
    try {
      const body: Record<string, string> = { email }
      if (status?.enabled) {
        body.current_password = emailPassword
        body.two_factor_code = emailCode
      }
      const response = await api.put('/auth/me', body)
      applySaved(response.data, 'email')
      setEmailPassword('')
      setEmailCode('')
      setEmailMessage({ type: 'success', text: t('accountSecurity.emailUpdated') })
    } catch (error) {
      setEmailMessage({
        type: 'error',
        text: getActionErrorMessage(error, t('accountSecurity.actions.updateEmail')),
      })
    } finally {
      setEmailBusy(false)
    }
  }

  const startEnable = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setTwoFactorMessage(null)
    setTwoFactorBusy(true)
    try {
      const response = await api.post('/auth/2fa/setup', { current_password: enablePassword })
      setSetup(response.data)
      setEnablePassword('')
      setRecoveryCodes([])
    } catch (error) {
      setTwoFactorMessage({
        type: 'error',
        text: getActionErrorMessage(error, t('accountSecurity.actions.setup')),
      })
    } finally {
      setTwoFactorBusy(false)
    }
  }

  const confirmSetup = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setTwoFactorMessage(null)
    setTwoFactorBusy(true)
    try {
      const response = await api.post('/auth/2fa/setup/confirm', { code: setupCode })
      setRecoveryCodes(response.data.recovery_codes ?? [])
      setSetup(null)
      setSetupCode('')
      setTwoFactorMessage({ type: 'success', text: t('accountSecurity.enabled') })
      await onStatusChanged()
    } catch (error) {
      setTwoFactorMessage({
        type: 'error',
        text: getActionErrorMessage(error, t('accountSecurity.actions.confirm')),
      })
    } finally {
      setTwoFactorBusy(false)
    }
  }

  const submitManage = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!manageAction) return
    setTwoFactorMessage(null)
    setTwoFactorBusy(true)
    const path = manageAction === 'disable' ? '/auth/2fa/disable' : '/auth/2fa/recovery-codes'
    try {
      const response = await api.post(path, {
        current_password: managePassword,
        code: manageCode,
      })
      setManagePassword('')
      setManageCode('')
      setManageAction(null)
      if (manageAction === 'disable') {
        setRecoveryCodes([])
        setTwoFactorMessage({ type: 'success', text: t('accountSecurity.disabled') })
        // The secrets warning may name you, so it reads again.
        void queryClient.invalidateQueries({ queryKey: SECRETS_STATUS_QUERY_KEY })
      } else {
        setRecoveryCodes(response.data.recovery_codes ?? [])
        setTwoFactorMessage({ type: 'success', text: t('accountSecurity.codesReplaced') })
      }
      await onStatusChanged()
    } catch (error) {
      setTwoFactorMessage({
        type: 'error',
        text: getActionErrorMessage(
          error,
          manageAction === 'disable'
            ? t('accountSecurity.actions.disable')
            : t('accountSecurity.actions.regenerate'),
        ),
      })
    } finally {
      setTwoFactorBusy(false)
    }
  }

  const signOutOthers = async () => {
    setSessionsMessage(null)
    setSessionsBusy(true)
    try {
      const response = await api.post('/auth/sessions/revoke-others')
      setSessionsMessage({
        type: 'success',
        text: t('accountSecurity.sessionsRevoked', { count: response.data.revoked }),
      })
    } catch (error) {
      setSessionsMessage({
        type: 'error',
        text: getActionErrorMessage(error, t('accountSecurity.actions.signOutOthers')),
      })
    } finally {
      setSessionsBusy(false)
    }
  }

  const banner = (message: Message) =>
    message && (
      <div
        role={message.type === 'error' ? 'alert' : 'status'}
        className={`flex items-start gap-2 rounded-lg border p-3 text-sm ${
          message.type === 'success'
            ? 'bg-success-500/10 border-success-500 text-success-500'
            : 'bg-danger-500/10 border-danger-500 text-danger-500'
        }`}
      >
        {message.type === 'success' ? (
          <CheckCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
        ) : (
          <AlertCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
        )}
        <span>{message.text}</span>
      </div>
    )

  return (
    <div className="space-y-4 rounded-lg border border-garage-border bg-garage-bg p-4">
      <div className="flex items-center gap-2">
        <ShieldCheck className="w-5 h-5 text-(--accent-fg)" />
        <h3 className="text-sm font-medium text-garage-text">
          {t('accountSecurity.title')}
        </h3>
      </div>

      <section className="space-y-3">
        <div className="flex items-center gap-2 text-sm font-medium text-garage-text">
          <Mail className="w-4 h-4" />
          {t('accountSecurity.emailTitle')}
        </div>
        <form onSubmit={updateEmail} className="space-y-3">
          {banner(emailMessage)}
          <div>
            <label htmlFor="account-security-email" className="mb-1.5 block text-xs font-medium text-garage-text">
              {t('accountSecurity.emailLabel')}
            </label>
            <input
              id="account-security-email"
              type="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              className="w-full rounded-lg border border-garage-border bg-garage-surface px-3 py-2 text-sm text-garage-text focus:border-transparent focus:outline-none focus:ring-2 focus:ring-primary"
              autoComplete="email"
              disabled={emailBusy}
            />
          </div>
          {status?.enabled && (
            <>
              <div>
                <label htmlFor="account-security-email-password" className="mb-1.5 block text-xs font-medium text-garage-text">
                  {t('accountSecurity.currentPassword')}
                </label>
                <input
                  id="account-security-email-password"
                  type="password"
                  value={emailPassword}
                  onChange={(event) => setEmailPassword(event.target.value)}
                  className="w-full rounded-lg border border-garage-border bg-garage-surface px-3 py-2 text-sm text-garage-text focus:border-transparent focus:outline-none focus:ring-2 focus:ring-primary"
                  autoComplete="current-password"
                  disabled={emailBusy}
                />
              </div>
              <div>
                <label htmlFor="account-security-email-code" className="mb-1.5 block text-xs font-medium text-garage-text">
                  {t('accountSecurity.codeLabel')}
                </label>
                <input
                  id="account-security-email-code"
                  type="text"
                  value={emailCode}
                  onChange={(event) => setEmailCode(event.target.value)}
                  className="w-full rounded-lg border border-garage-border bg-garage-surface px-3 py-2 text-sm text-garage-text focus:border-transparent focus:outline-none focus:ring-2 focus:ring-primary"
                  autoComplete="one-time-code"
                  disabled={emailBusy}
                />
              </div>
            </>
          )}
          <button
            type="submit"
            disabled={emailBusy || !email || email === user.email}
            className="flex w-full items-center justify-center gap-2 rounded-lg border border-garage-border px-3 py-2 text-sm font-medium text-garage-text hover:bg-garage-surface-light disabled:cursor-not-allowed disabled:opacity-50"
          >
            {emailBusy ? <Loader className="w-4 h-4 animate-spin" /> : <Mail className="w-4 h-4" />}
            {t('accountSecurity.updateEmail')}
          </button>
        </form>
      </section>

      <section className="space-y-3 border-t border-garage-border pt-4">
        <div className="flex items-center gap-2 text-sm font-medium text-garage-text">
          <KeyRound className="w-4 h-4" />
          {t('accountSecurity.twoFactorTitle')}
        </div>
        {banner(twoFactorMessage)}
        {recoveryCodes.length > 0 && (
          <div className="space-y-3 rounded-lg border border-warning-500/40 bg-warning-500/10 p-3">
            <p className="text-sm font-medium text-garage-text">
              {t('accountSecurity.recoveryCodesTitle')}
            </p>
            <p className="text-xs text-garage-text-muted">
              {t('accountSecurity.recoveryCodesHint')}
            </p>
            <div className="grid grid-cols-2 gap-2 font-mono text-sm text-garage-text">
              {recoveryCodes.map((recoveryCode) => (
                <span key={recoveryCode}>{recoveryCode}</span>
              ))}
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => copyText(recoveryCodes.join('\n'))}
                className="flex items-center gap-2 rounded-lg border border-garage-border px-3 py-2 text-xs text-garage-text-muted hover:text-garage-text"
              >
                <Copy className="w-4 h-4" />
                {t('accountSecurity.copy')}
              </button>
              <button
                type="button"
                onClick={() => setRecoveryCodes([])}
                className="rounded-lg border border-garage-border px-3 py-2 text-xs text-garage-text-muted hover:text-garage-text"
              >
                {t('accountSecurity.done')}
              </button>
            </div>
          </div>
        )}

        {!status ? (
          <p className="text-sm text-garage-text-muted">
            <Loader className="mr-2 inline w-4 h-4 animate-spin" />
            {t('accountSecurity.loading')}
          </p>
        ) : !status.available ? (
          <p className="text-sm text-garage-text-muted">{t('accountSecurity.localPasswordRequired')}</p>
        ) : status.enabled ? (
          <>
            <p className="text-sm text-garage-text">
              {t('accountSecurity.enabled')}
              {status.required && (
                <span className="ml-2 rounded bg-primary/15 px-2 py-0.5 text-xs text-(--accent-fg)">
                  {t('accountSecurity.required')}
                </span>
              )}
            </p>
            <p className="text-xs text-garage-text-muted">
              {t('accountSecurity.recoveryRemaining', { count: status.recovery_codes_remaining })}
            </p>
            {status.required && (
              <p className="text-xs text-garage-text-muted">{t('accountSecurity.requiredHint')}</p>
            )}
            {manageAction ? (
              <form onSubmit={submitManage} className="space-y-3">
                <div>
                  <label htmlFor="account-security-manage-password" className="mb-1.5 block text-xs font-medium text-garage-text">
                    {t('accountSecurity.currentPassword')}
                  </label>
                  <input
                    id="account-security-manage-password"
                    type="password"
                    value={managePassword}
                    onChange={(event) => setManagePassword(event.target.value)}
                    className="w-full rounded-lg border border-garage-border bg-garage-surface px-3 py-2 text-sm text-garage-text focus:border-transparent focus:outline-none focus:ring-2 focus:ring-primary"
                    autoComplete="current-password"
                    required
                    disabled={twoFactorBusy}
                  />
                </div>
                <div>
                  <label htmlFor="account-security-manage-code" className="mb-1.5 block text-xs font-medium text-garage-text">
                    {t('accountSecurity.codeLabel')}
                  </label>
                  <input
                    id="account-security-manage-code"
                    type="text"
                    value={manageCode}
                    onChange={(event) => setManageCode(event.target.value)}
                    className="w-full rounded-lg border border-garage-border bg-garage-surface px-3 py-2 text-sm text-garage-text focus:border-transparent focus:outline-none focus:ring-2 focus:ring-primary"
                    autoComplete="one-time-code"
                    required
                    disabled={twoFactorBusy}
                  />
                </div>
                <div className="flex gap-2">
                  <button
                    type="submit"
                    disabled={twoFactorBusy}
                    className="flex flex-1 items-center justify-center gap-2 rounded-lg bg-primary px-3 py-2 text-sm font-medium text-(--accent-on-solid) disabled:opacity-50"
                  >
                    {twoFactorBusy && <Loader className="w-4 h-4 animate-spin" />}
                    {manageAction === 'disable'
                      ? t('accountSecurity.actions.disable')
                      : t('accountSecurity.actions.regenerate')}
                  </button>
                  <button
                    type="button"
                    onClick={() => setManageAction(null)}
                    disabled={twoFactorBusy}
                    className="rounded-lg border border-garage-border px-3 py-2 text-sm text-garage-text-muted hover:text-garage-text"
                  >
                    {t('accountSecurity.cancel')}
                  </button>
                </div>
              </form>
            ) : (
              <div className="flex flex-wrap gap-2">
                {!status.required && (
                  <button
                    type="button"
                    onClick={() => setManageAction('disable')}
                    className="rounded-lg border border-garage-border px-3 py-2 text-xs text-garage-text hover:bg-garage-surface-light"
                  >
                    {t('accountSecurity.disable')}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setManageAction('regenerate')}
                  className="rounded-lg border border-garage-border px-3 py-2 text-xs text-garage-text hover:bg-garage-surface-light"
                >
                  {t('accountSecurity.regenerate')}
                </button>
              </div>
            )}
          </>
        ) : setup ? (
          <form onSubmit={confirmSetup} className="space-y-3">
            <p className="text-sm text-garage-text">{t('accountSecurity.setupPrompt')}</p>
            <div className="flex justify-center rounded-lg bg-white p-3">
              <QRCodeSVG
                value={setup.otpauth_uri}
                size={170}
                marginSize={2}
                title={t('accountSecurity.qrTitle')}
              />
            </div>
            <p className="text-xs text-garage-text-muted">{t('accountSecurity.manualSecret')}</p>
            <div className="flex items-center gap-2">
              <code className="flex-1 break-all rounded bg-garage-surface px-2 py-1.5 font-mono text-xs text-garage-text">
                {setup.secret}
              </code>
              <button
                type="button"
                onClick={() => copyText(setup.secret)}
                className="rounded border border-garage-border p-1.5 text-garage-text-muted hover:text-garage-text"
                aria-label={t('accountSecurity.copy')}
              >
                <Copy className="w-4 h-4" />
              </button>
            </div>
            <div>
              <label htmlFor="account-security-setup-code" className="mb-1.5 block text-xs font-medium text-garage-text">
                {t('accountSecurity.codeLabel')}
              </label>
              <input
                id="account-security-setup-code"
                type="text"
                value={setupCode}
                onChange={(event) => setSetupCode(event.target.value)}
                className="w-full rounded-lg border border-garage-border bg-garage-surface px-3 py-2 text-sm text-garage-text focus:border-transparent focus:outline-none focus:ring-2 focus:ring-primary"
                autoComplete="one-time-code"
                required
                disabled={twoFactorBusy}
              />
            </div>
            <div className="flex gap-2">
              <button
                type="submit"
                disabled={twoFactorBusy}
                className="flex flex-1 items-center justify-center gap-2 rounded-lg bg-primary px-3 py-2 text-sm font-medium text-(--accent-on-solid) disabled:opacity-50"
              >
                {twoFactorBusy && <Loader className="w-4 h-4 animate-spin" />}
                {t('accountSecurity.confirm')}
              </button>
              <button
                type="button"
                onClick={() => {
                  setSetup(null)
                  setSetupCode('')
                }}
                disabled={twoFactorBusy}
                className="rounded-lg border border-garage-border px-3 py-2 text-sm text-garage-text-muted hover:text-garage-text"
              >
                {t('accountSecurity.cancel')}
              </button>
            </div>
          </form>
        ) : (
          <>
            <p className="text-sm text-garage-text-muted">
              {status.required ? t('accountSecurity.requiredNotEnabled') : t('accountSecurity.notEnabled')}
            </p>
            <form onSubmit={startEnable} className="space-y-3">
              <div>
                <label htmlFor="account-security-enable-password" className="mb-1.5 block text-xs font-medium text-garage-text">
                  {t('accountSecurity.currentPassword')}
                </label>
                <input
                  id="account-security-enable-password"
                  type="password"
                  value={enablePassword}
                  onChange={(event) => setEnablePassword(event.target.value)}
                  className="w-full rounded-lg border border-garage-border bg-garage-surface px-3 py-2 text-sm text-garage-text focus:border-transparent focus:outline-none focus:ring-2 focus:ring-primary"
                  autoComplete="current-password"
                  required
                  disabled={twoFactorBusy}
                />
              </div>
              <button
                type="submit"
                disabled={twoFactorBusy}
                className="flex w-full items-center justify-center gap-2 rounded-lg bg-primary px-3 py-2 text-sm font-medium text-(--accent-on-solid) disabled:opacity-50"
              >
                {twoFactorBusy ? <Loader className="w-4 h-4 animate-spin" /> : <ShieldCheck className="w-4 h-4" />}
                {t('accountSecurity.enable')}
              </button>
            </form>
          </>
        )}
      </section>

      <section className="space-y-3 border-t border-garage-border pt-4">
        <div className="flex items-center gap-2 text-sm font-medium text-garage-text">
          <MonitorSmartphone className="w-4 h-4" />
          {t('accountSecurity.sessionsTitle')}
        </div>
        {banner(sessionsMessage)}
        <button
          type="button"
          onClick={() => void signOutOthers()}
          disabled={sessionsBusy}
          className="flex w-full items-center justify-center gap-2 rounded-lg border border-garage-border px-3 py-2 text-sm text-garage-text hover:bg-garage-surface-light disabled:opacity-50"
        >
          {sessionsBusy ? <Loader className="w-4 h-4 animate-spin" /> : <MonitorSmartphone className="w-4 h-4" />}
          {t('accountSecurity.signOutOthers')}
        </button>
      </section>
    </div>
  )
}
