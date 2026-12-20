import { useTranslation } from 'react-i18next'
import { useCallback, useEffect, useMemo, useState, type SyntheticEvent } from 'react'
import { Shield, Info, AlertTriangle, Users, Key, CheckCircle, AlertCircle, Eye, EyeOff, Loader } from 'lucide-react'
import { useAuth } from '@/contexts/AuthContext'
import api from '@/services/api'
import { makePasswordSchema, getPasswordStrength } from '@/schemas/auth'
import { withBase } from '@/utils/basePath'
import { getActionErrorMessage } from '@/utils/httpErrorHandler'
import FormModalWrapper from '../FormModalWrapper'
import AccountSecurityPanel, { type TwoFactorStatus } from '@/components/settings/AccountSecurityPanel'
import type { components } from '@/types/api.generated'

type User = components['schemas']['UserResponse']

interface LocalAuthModalProps {
  isOpen: boolean
  onClose: () => void
  authEverEnabled: boolean
  userCount: number
  users: User[]
  onShowUserManagement: () => void
  onShowAddUser: () => void
  /** A self-service account dialog, not the admin's family-management one. */
  selfService?: boolean
  /** Overrides the local-authentication title for the self-service dialog. */
  title?: string
}

export default function LocalAuthModal({
  isOpen,
  onClose,
  authEverEnabled,
  userCount,
  users,
  onShowUserManagement,
  onShowAddUser,
  selfService = false,
  title,
}: LocalAuthModalProps) {
  const { t } = useTranslation('forms')
  const { isAuthenticated, isAdmin } = useAuth()

  // Password change state
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmNewPassword, setConfirmNewPassword] = useState('')
  const [showCurrentPassword, setShowCurrentPassword] = useState(false)
  const [showNewPassword, setShowNewPassword] = useState(false)
  const [showConfirmNewPassword, setShowConfirmNewPassword] = useState(false)
  const [passwordChangeLoading, setPasswordChangeLoading] = useState(false)
  const [passwordChangeMessage, setPasswordChangeMessage] = useState<{ type: 'success' | 'error', text: string } | null>(null)
  const [twoFactorStatus, setTwoFactorStatus] = useState<TwoFactorStatus | null>(null)
  const [twoFactorCode, setTwoFactorCode] = useState('')

  // Zod bakes its messages in at construction, so the schema is rebuilt when
  // the language changes. Nothing else depends on it — no fetch, no reset() —
  // so a rebuild can't discard what the user typed.
  const passwordSchema = useMemo(() => makePasswordSchema(t), [t])

  // Strength of the new password. getPasswordStrength returns a stable
  // identifier ('weak' | 'medium' | 'strong') — branch on that, never on the
  // translated text.
  const newPasswordStrength = getPasswordStrength(newPassword)
  const newPasswordStrengthLabel =
    newPasswordStrength.level === 'strong'
      ? t('localAuthModalExtra.strength.strong')
      : newPasswordStrength.level === 'medium'
        ? t('localAuthModalExtra.strength.medium')
        : t('localAuthModalExtra.strength.weak')

  const refreshTwoFactor = useCallback(async () => {
    if (!isAuthenticated) return
    try {
      const response = await api.get('/auth/2fa')
      setTwoFactorStatus(response.data)
    } catch {
      setTwoFactorStatus(null)
    }
  }, [isAuthenticated])

  useEffect(() => {
    if (isOpen && isAuthenticated) void refreshTwoFactor()
  }, [isOpen, isAuthenticated, refreshTwoFactor])

  // Handle password change
  const handlePasswordChange = async (e: SyntheticEvent<HTMLFormElement>) => {
    e.preventDefault()
    setPasswordChangeMessage(null)

    // Validation
    if (!currentPassword || !newPassword || !confirmNewPassword) {
      setPasswordChangeMessage({ type: 'error', text: t('modal.localAuth.allFieldsRequired') })
      return
    }

    if (newPassword !== confirmNewPassword) {
      setPasswordChangeMessage({ type: 'error', text: t('modal.localAuth.passwordsDoNotMatch') })
      return
    }
    if (twoFactorStatus?.enabled && !twoFactorCode.trim()) {
      setPasswordChangeMessage({ type: 'error', text: t('modal.localAuth.twoFactorCodeRequired') })
      return
    }

    // Validate password strength using Zod schema
    try {
      passwordSchema.parse(newPassword)
    } catch (err) {
      if (err instanceof Error) {
        // Zod 4.4.3's ZodError has no `.errors` property at all (only
        // `.issues` — `.errors` was a v3-only alias this codebase never
        // ran against), so reading `.errors` here always returned
        // `undefined` and this branch fell straight to the generic fallback.
        const zodError = err as { issues?: Array<{ message: string }> }
        const errorMessage = zodError.issues?.[0]?.message || t('modal.localAuth.passwordRequirementsNotMet')
        setPasswordChangeMessage({ type: 'error', text: errorMessage })
      } else {
        setPasswordChangeMessage({ type: 'error', text: t('modal.localAuth.passwordRequirementsNotMet') })
      }
      return
    }

    setPasswordChangeLoading(true)

    try {
      await api.put('/auth/me/password', {
        current_password: currentPassword,
        new_password: newPassword,
        ...(twoFactorStatus?.enabled ? { two_factor_code: twoFactorCode } : {}),
      })

      setPasswordChangeMessage({ type: 'success', text: t('modal.localAuth.passwordChanged') })

      // Clear form
      setCurrentPassword('')
      setNewPassword('')
      setConfirmNewPassword('')
      setTwoFactorCode('')

      // Clear message after 5 seconds
      setTimeout(() => setPasswordChangeMessage(null), 5000)
    } catch (error) {
      setPasswordChangeMessage({
        type: 'error',
        text: getActionErrorMessage(error, t('modal.localAuth.changePasswordAction')),
      })
    } finally {
      setPasswordChangeLoading(false)
    }
  }

  // Reset form when modal closes
  const handleClose = () => {
    setCurrentPassword('')
    setNewPassword('')
    setConfirmNewPassword('')
    setTwoFactorCode('')
    setPasswordChangeMessage(null)
    onClose()
  }

  return (
    <FormModalWrapper
      title={title ?? t('modal.localAuth.title')}
      onClose={handleClose}
      isOpen={isOpen}
      nested
      width="md"
      icon={Shield}
      footer={
        <div className="flex justify-end">
          <button
            onClick={handleClose}
            className="px-4 py-2 text-sm font-medium text-garage-text bg-garage-bg border border-garage-border rounded-lg hover:bg-garage-surface-light transition-colors"
          >
            {t('modal.localAuth.close')}
          </button>
        </div>
      }
    >
      <div className="space-y-4">
        {/* Case 1: Auth never enabled - show registration option */}
        {!authEverEnabled && (
            <div className="p-4 bg-primary/10 border border-primary/30 rounded-lg">
              <div className="flex items-start gap-3">
                <Info className="w-5 h-5 text-(--accent-fg) flex-shrink-0 mt-0.5" />
                <div className="flex-1">
                  <strong className="font-semibold text-garage-text">{t('modal.enableLocalAuth')}</strong>
                  <p className="mt-1 text-sm text-garage-text">
                    {t('modal.localAuth.notSetUpDesc')}
                  </p>
                  <p className="mt-2 text-xs text-garage-text-muted">
                    {t('modal.localAuth.firstUserAdminNote')}
                  </p>
                  <a
                    href={withBase('/register')}
                    className="mt-3 inline-flex items-center gap-2 px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors text-sm font-medium"
                  >
                    {t('modal.localAuth.registerFirstUser')}
                  </a>
                </div>
              </div>
            </div>
          )}

          {/* Case 2: Auth enabled, user is admin */}
          {authEverEnabled && isAdmin && isAuthenticated && (
            <>
              {/* User Management Section - Only show if multiple users */}
              {!selfService && userCount > 1 && (
                <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-3">
                      <Users className="w-5 h-5 text-(--accent-fg)" />
                      <div>
                        <div className="text-sm font-medium text-garage-text">{t('modal.userManagement')}</div>
                        <div className="text-xs text-garage-text-muted mt-0.5">
                          {t('modal.localAuth.registeredUsers', { count: userCount })}
                        </div>
                      </div>
                    </div>
                    <button
                      onClick={() => {
                        handleClose()
                        onShowUserManagement()
                      }}
                      className="px-3 py-1.5 text-sm bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors"
                    >
                      {t('modal.localAuth.manageUsers')}
                    </button>
                  </div>
                </div>
              )}

              {/* Quick user preview */}
              {!selfService && users.length > 0 && (
                <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                  <div className="flex items-center justify-between mb-3">
                    <div className="text-sm font-medium text-garage-text">
                      {t('modal.localAuth.userCount', { count: userCount })}
                    </div>
                    <button
                      onClick={() => {
                        handleClose()
                        onShowAddUser()
                      }}
                      className="px-3 py-1.5 text-sm bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors"
                    >
                      {t('modal.addUser')}
                    </button>
                  </div>

                  {/* First 3 users preview */}
                  <div className="space-y-2">
                    {users.slice(0, 3).map((user) => (
                      <div key={user.id} className="flex items-center justify-between text-sm py-2 border-b border-garage-border last:border-0">
                        <div className="flex items-center gap-2">
                          <span className="text-garage-text">{user.username}</span>
                          {user.is_admin && (
                            <span className="px-1.5 py-0.5 text-xs bg-primary/20 text-(--accent-fg) rounded">{t('modal.localAuth.adminBadge')}</span>
                          )}
                          {user.auth_method === 'oidc' && (
                            <span className="px-1.5 py-0.5 text-xs bg-warning/20 text-warning rounded">OIDC</span>
                          )}
                          {!user.is_active && (
                            <span className="px-1.5 py-0.5 text-xs bg-danger/20 text-danger rounded">{t('modal.inactive')}</span>
                          )}
                        </div>
                        <span className="text-garage-text-muted text-xs">{user.email}</span>
                      </div>
                    ))}
                    {userCount > 3 && (
                      <div className="text-xs text-garage-text-muted text-center pt-2">
                        {t('modal.localAuth.moreUsers', { count: userCount - 3 })}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* Change Password Section */}
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <div className="flex items-start gap-3">
                  <Key className="w-5 h-5 text-(--accent-fg) flex-shrink-0 mt-0.5" />
                  <div className="flex-1">
                    <div className="text-sm font-medium text-garage-text mb-4">{t('modal.changePassword')}</div>

                    <form onSubmit={handlePasswordChange} className="space-y-4">
                      {/* Password Change Message */}
                      {passwordChangeMessage && (
                        <div className={`p-3 rounded-lg border flex items-start gap-2 text-sm ${
                          passwordChangeMessage.type === 'success'
                            ? 'bg-success-500/10 border-success-500 text-success-500'
                            : 'bg-danger-500/10 border-danger-500 text-danger-500'
                        }`}>
                          {passwordChangeMessage.type === 'success' ? (
                            <CheckCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                          ) : (
                            <AlertCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                          )}
                          <div className="flex-1">{passwordChangeMessage.text}</div>
                        </div>
                      )}

                      {/* Current Password */}
                      <div>
                        <label htmlFor="current-password-modal" className="block text-xs font-medium text-garage-text mb-1.5">
                          {t('modal.localAuth.currentPassword')}
                        </label>
                        <div className="relative">
                          <input
                            id="current-password-modal"
                            type={showCurrentPassword ? 'text' : 'password'}
                            value={currentPassword}
                            onChange={(e) => setCurrentPassword(e.target.value)}
                            className="w-full px-3 py-2 pr-10 bg-garage-surface border border-garage-border rounded-lg text-sm text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                            placeholder={t('modal.localAuth.enterCurrentPassword')}
                            autoComplete="current-password"
                            disabled={passwordChangeLoading}
                          />
                          <button
                            type="button"
                            onClick={() => setShowCurrentPassword(!showCurrentPassword)}
                            className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 text-garage-text-muted hover:text-garage-text transition-colors"
                            aria-label={showCurrentPassword ? t('modal.localAuth.hidePassword') : t('modal.localAuth.showPassword')}
                            tabIndex={-1}
                          >
                            {showCurrentPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                          </button>
                        </div>
                      </div>

                      {/* New Password */}
                      <div>
                        <label htmlFor="new-password-modal" className="block text-xs font-medium text-garage-text mb-1.5">
                          {t('modal.localAuth.newPassword')}
                        </label>
                        <div className="relative">
                          <input
                            id="new-password-modal"
                            type={showNewPassword ? 'text' : 'password'}
                            value={newPassword}
                            onChange={(e) => setNewPassword(e.target.value)}
                            className="w-full px-3 py-2 pr-10 bg-garage-surface border border-garage-border rounded-lg text-sm text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                            placeholder={t('modal.localAuth.enterNewPassword')}
                            autoComplete="new-password"
                            disabled={passwordChangeLoading}
                          />
                          <button
                            type="button"
                            onClick={() => setShowNewPassword(!showNewPassword)}
                            className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 text-garage-text-muted hover:text-garage-text transition-colors"
                            aria-label={showNewPassword ? t('modal.localAuth.hidePassword') : t('modal.localAuth.showPassword')}
                            tabIndex={-1}
                          >
                            {showNewPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                          </button>
                        </div>

                        {/* Password Strength Indicator */}
                        {newPassword && (
                          <div className="mt-2">
                            <div className="flex items-center gap-2 mb-1">
                              <div className="flex-1 h-1 bg-garage-surface rounded-full overflow-hidden">
                                <div
                                  className={`h-full transition-all duration-300 ${
                                    newPasswordStrength.color.replace('text-', 'bg-')
                                  }`}
                                  style={{ width: `${(newPasswordStrength.score / 6) * 100}%` }}
                                />
                              </div>
                              <span className={`text-xs font-medium ${newPasswordStrength.color}`}>
                                {newPasswordStrengthLabel}
                              </span>
                            </div>
                            <p className="text-xs text-garage-text-muted">
                              {t('modal.localAuth.passwordRequirements')}
                            </p>
                          </div>
                        )}
                      </div>

                      {/* Confirm New Password */}
                      <div>
                        <label htmlFor="confirm-new-password-modal" className="block text-xs font-medium text-garage-text mb-1.5">
                          {t('modal.localAuth.confirmNewPassword')}
                        </label>
                        <div className="relative">
                          <input
                            id="confirm-new-password-modal"
                            type={showConfirmNewPassword ? 'text' : 'password'}
                            value={confirmNewPassword}
                            onChange={(e) => setConfirmNewPassword(e.target.value)}
                            className="w-full px-3 py-2 pr-10 bg-garage-surface border border-garage-border rounded-lg text-sm text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                            placeholder={t('modal.localAuth.confirmNewPasswordPlaceholder')}
                            autoComplete="new-password"
                            disabled={passwordChangeLoading}
                          />
                          <button
                            type="button"
                            onClick={() => setShowConfirmNewPassword(!showConfirmNewPassword)}
                            className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 text-garage-text-muted hover:text-garage-text transition-colors"
                            aria-label={showConfirmNewPassword ? t('modal.localAuth.hidePassword') : t('modal.localAuth.showPassword')}
                            tabIndex={-1}
                          >
                            {showConfirmNewPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                          </button>
                        </div>
                      </div>

                      {twoFactorStatus?.enabled && (
                        <div>
                          <label htmlFor="two-factor-code-modal" className="block text-xs font-medium text-garage-text mb-1.5">
                            {t('modal.localAuth.twoFactorCode')}
                          </label>
                          <input
                            id="two-factor-code-modal"
                            type="text"
                            value={twoFactorCode}
                            onChange={(e) => setTwoFactorCode(e.target.value)}
                            className="w-full px-3 py-2 bg-garage-surface border border-garage-border rounded-lg text-sm text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                            autoComplete="one-time-code"
                            disabled={passwordChangeLoading}
                          />
                          <p className="mt-1 text-xs text-garage-text-muted">
                            {t('modal.localAuth.twoFactorCodeHint')}
                          </p>
                        </div>
                      )}

                      {/* Submit Button */}
                      <button
                        type="submit"
                        disabled={passwordChangeLoading}
                        className="w-full flex items-center justify-center gap-2 px-4 py-2 bg-gray-700 border border-gray-600 hover:bg-gray-800 text-white text-sm font-medium rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                      >
                        {passwordChangeLoading ? (
                          <>
                            <Loader className="w-4 h-4 animate-spin" />
                            {t('modal.changingPassword')}
                          </>
                        ) : (
                          <>
                            <Key className="w-4 h-4" />
                            {t('modal.changePassword')}
                          </>
                        )}
                      </button>
                    </form>
                  </div>
                </div>
              </div>
            </>
          )}

          {/* Case 3: Auth enabled, user is regular user (logged in) */}
          {authEverEnabled && !isAdmin && isAuthenticated && (
            <>
              {!selfService && (
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <div className="flex items-start gap-3">
                  <AlertCircle className="w-5 h-5 text-garage-text-muted flex-shrink-0 mt-0.5" />
                  <div className="text-sm text-garage-text-muted">
                    <strong>{t('modal.localAuth.adminOnlyLabel')}</strong>
                    <p className="mt-1">
                      {t('modal.localAuth.adminOnlyDesc')}
                    </p>
                  </div>
                </div>
              </div>
              )}

              {/* Change Password Section for Regular Users */}
              <div className="p-4 bg-garage-bg border border-garage-border rounded-lg">
                <div className="flex items-start gap-3">
                  <Key className="w-5 h-5 text-(--accent-fg) flex-shrink-0 mt-0.5" />
                  <div className="flex-1">
                    <div className="text-sm font-medium text-garage-text mb-4">{t('modal.changePassword')}</div>

                    <form onSubmit={handlePasswordChange} className="space-y-4">
                      {/* Password Change Message */}
                      {passwordChangeMessage && (
                        <div className={`p-3 rounded-lg border flex items-start gap-2 text-sm ${
                          passwordChangeMessage.type === 'success'
                            ? 'bg-success-500/10 border-success-500 text-success-500'
                            : 'bg-danger-500/10 border-danger-500 text-danger-500'
                        }`}>
                          {passwordChangeMessage.type === 'success' ? (
                            <CheckCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                          ) : (
                            <AlertCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                          )}
                          <div className="flex-1">{passwordChangeMessage.text}</div>
                        </div>
                      )}

                      {/* Current Password */}
                      <div>
                        <label htmlFor="current-password-user-modal" className="block text-xs font-medium text-garage-text mb-1.5">
                          {t('modal.localAuth.currentPassword')}
                        </label>
                        <div className="relative">
                          <input
                            id="current-password-user-modal"
                            type={showCurrentPassword ? 'text' : 'password'}
                            value={currentPassword}
                            onChange={(e) => setCurrentPassword(e.target.value)}
                            className="w-full px-3 py-2 pr-10 bg-garage-surface border border-garage-border rounded-lg text-sm text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                            placeholder={t('modal.localAuth.enterCurrentPassword')}
                            autoComplete="current-password"
                            disabled={passwordChangeLoading}
                          />
                          <button
                            type="button"
                            onClick={() => setShowCurrentPassword(!showCurrentPassword)}
                            className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 text-garage-text-muted hover:text-garage-text transition-colors"
                            aria-label={showCurrentPassword ? t('modal.localAuth.hidePassword') : t('modal.localAuth.showPassword')}
                            tabIndex={-1}
                          >
                            {showCurrentPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                          </button>
                        </div>
                      </div>

                      {/* New Password */}
                      <div>
                        <label htmlFor="new-password-user-modal" className="block text-xs font-medium text-garage-text mb-1.5">
                          {t('modal.localAuth.newPassword')}
                        </label>
                        <div className="relative">
                          <input
                            id="new-password-user-modal"
                            type={showNewPassword ? 'text' : 'password'}
                            value={newPassword}
                            onChange={(e) => setNewPassword(e.target.value)}
                            className="w-full px-3 py-2 pr-10 bg-garage-surface border border-garage-border rounded-lg text-sm text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                            placeholder={t('modal.localAuth.enterNewPassword')}
                            autoComplete="new-password"
                            disabled={passwordChangeLoading}
                          />
                          <button
                            type="button"
                            onClick={() => setShowNewPassword(!showNewPassword)}
                            className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 text-garage-text-muted hover:text-garage-text transition-colors"
                            aria-label={showNewPassword ? t('modal.localAuth.hidePassword') : t('modal.localAuth.showPassword')}
                            tabIndex={-1}
                          >
                            {showNewPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                          </button>
                        </div>

                        {/* Password Strength Indicator */}
                        {newPassword && (
                          <div className="mt-2">
                            <div className="flex items-center gap-2 mb-1">
                              <div className="flex-1 h-1 bg-garage-surface rounded-full overflow-hidden">
                                <div
                                  className={`h-full transition-all duration-300 ${
                                    newPasswordStrength.color.replace('text-', 'bg-')
                                  }`}
                                  style={{ width: `${(newPasswordStrength.score / 6) * 100}%` }}
                                />
                              </div>
                              <span className={`text-xs font-medium ${newPasswordStrength.color}`}>
                                {newPasswordStrengthLabel}
                              </span>
                            </div>
                            <p className="text-xs text-garage-text-muted">
                              {t('modal.localAuth.passwordRequirements')}
                            </p>
                          </div>
                        )}
                      </div>

                      {/* Confirm New Password */}
                      <div>
                        <label htmlFor="confirm-new-password-user-modal" className="block text-xs font-medium text-garage-text mb-1.5">
                          {t('modal.localAuth.confirmNewPassword')}
                        </label>
                        <div className="relative">
                          <input
                            id="confirm-new-password-user-modal"
                            type={showConfirmNewPassword ? 'text' : 'password'}
                            value={confirmNewPassword}
                            onChange={(e) => setConfirmNewPassword(e.target.value)}
                            className="w-full px-3 py-2 pr-10 bg-garage-surface border border-garage-border rounded-lg text-sm text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                            placeholder={t('modal.localAuth.confirmNewPasswordPlaceholder')}
                            autoComplete="new-password"
                            disabled={passwordChangeLoading}
                          />
                          <button
                            type="button"
                            onClick={() => setShowConfirmNewPassword(!showConfirmNewPassword)}
                            className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 text-garage-text-muted hover:text-garage-text transition-colors"
                            aria-label={showConfirmNewPassword ? t('modal.localAuth.hidePassword') : t('modal.localAuth.showPassword')}
                            tabIndex={-1}
                          >
                            {showConfirmNewPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                          </button>
                        </div>
                      </div>

                      {twoFactorStatus?.enabled && (
                        <div>
                          <label htmlFor="two-factor-code-user-modal" className="block text-xs font-medium text-garage-text mb-1.5">
                            {t('modal.localAuth.twoFactorCode')}
                          </label>
                          <input
                            id="two-factor-code-user-modal"
                            type="text"
                            value={twoFactorCode}
                            onChange={(e) => setTwoFactorCode(e.target.value)}
                            className="w-full px-3 py-2 bg-garage-surface border border-garage-border rounded-lg text-sm text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                            autoComplete="one-time-code"
                            disabled={passwordChangeLoading}
                          />
                          <p className="mt-1 text-xs text-garage-text-muted">
                            {t('modal.localAuth.twoFactorCodeHint')}
                          </p>
                        </div>
                      )}

                      {/* Submit Button */}
                      <button
                        type="submit"
                        disabled={passwordChangeLoading}
                        className="w-full flex items-center justify-center gap-2 px-4 py-2 bg-gray-700 border border-gray-600 hover:bg-gray-800 text-white text-sm font-medium rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                      >
                        {passwordChangeLoading ? (
                          <>
                            <Loader className="w-4 h-4 animate-spin" />
                            {t('modal.changingPassword')}
                          </>
                        ) : (
                          <>
                            <Key className="w-4 h-4" />
                            {t('modal.changePassword')}
                          </>
                        )}
                      </button>
                    </form>
                  </div>
                </div>
              </div>
            </>
          )}

          {authEverEnabled && isAuthenticated && (
            <AccountSecurityPanel
              status={twoFactorStatus}
              onStatusChanged={refreshTwoFactor}
            />
          )}

          {/* Case 4: Auth enabled, user not logged in */}
          {authEverEnabled && !isAuthenticated && (
            <div className="p-4 bg-warning-500/10 border border-warning-500/30 rounded-lg">
              <div className="flex items-start gap-3">
                <AlertTriangle className="w-5 h-5 text-warning-500 flex-shrink-0 mt-0.5" />
                <div className="flex-1">
                  <strong className="font-semibold text-warning-500">{t('modal.authRequired')}</strong>
                  <p className="mt-1 text-sm text-garage-text">
                    {t('modal.localAuth.loginRequiredDesc')}
                  </p>
                  <a
                    href={withBase('/login')}
                    className="mt-3 inline-flex items-center gap-2 px-4 py-2 bg-primary text-(--accent-on-solid) rounded-lg hover:bg-primary/90 transition-colors text-sm font-medium"
                  >
                    {t('modal.localAuth.login')}
                  </a>
                </div>
              </div>
            </div>
          )}
      </div>
    </FormModalWrapper>
  )
}
