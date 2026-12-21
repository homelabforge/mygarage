import { useTranslation } from 'react-i18next'
import { useState, useEffect, useMemo, type SyntheticEvent } from 'react'
import { Eye, EyeOff, UserCog, UserPlus } from 'lucide-react'
import { toast } from 'sonner'
import { useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { SECRETS_STATUS_QUERY_KEY } from '@/hooks/queries/useSecretsStatus'
import { useLastWhile } from '@/hooks/useLastWhile'
import { getActionErrorMessage } from '@/utils/httpErrorHandler'
import { Button, Drawer, Select, useConfirm } from '@/components/ui'
import { makePasswordSchema } from '@/schemas/auth'
import { RELATIONSHIP_PRESETS } from '@/types/family'
import type { components } from '@/types/api.generated'

type User = components['schemas']['UserResponse']

interface TwoFactorState {
  enabled: boolean
  required: boolean
  available: boolean
  recovery_codes_remaining: number
}

interface AddEditUserModalProps {
  isOpen: boolean
  onClose: () => void
  user?: User | null
  onSave: () => void
  currentUserId: number
  activeAdminCount: number
}

export default function AddEditUserModal({ isOpen, onClose, user: userProp, onSave, currentUserId, activeAdminCount }: AddEditUserModalProps) {
  const { t } = useTranslation('forms')
  const confirm = useConfirm()
  const queryClient = useQueryClient()
  // Family nulls the user in the same render that closes this, so hang on to
  // whoever was showing. Otherwise the slide-out flashes a blank Add user form.
  const user = useLastWhile(userProp ?? null, isOpen)
  const isEditMode = !!user
  const isOidc = isEditMode && user?.auth_method === 'oidc'
  const isSelf = isEditMode && user?.id === currentUserId
  // The last active admin can't be disabled, whoever it is, not only you.
  // The server refuses it too.
  const isLastActiveAdmin = !!user && user.is_admin && user.is_active && activeAdminCount === 1
  // You can't change your own role when you're that last admin. With auth on
  // it's the same as isLastActiveAdmin; with auth off the server refuses it.
  const isSelfLastActiveAdmin = isLastActiveAdmin && user?.id === currentUserId
  const [formData, setFormData] = useState({
    username: '',
    email: '',
    full_name: '',
    password: '',
    confirmPassword: '',
    is_admin: false,
    is_active: true,
    relationship: '' as string,
    relationship_custom: '',
  })
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [loading, setLoading] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [showConfirmPassword, setShowConfirmPassword] = useState(false)
  const [twoFactor, setTwoFactor] = useState<TwoFactorState | null>(null)
  const [twoFactorResetting, setTwoFactorResetting] = useState(false)
  const [twoFactorOpen, setTwoFactorOpen] = useState(false)
  const [twoFactorLoading, setTwoFactorLoading] = useState(false)

  // Zod bakes its messages in at construction, so the schema is rebuilt when
  // the language changes. It is only read inside the submit handler — it is
  // deliberately NOT a dependency of the reset effect below, which would wipe
  // the form on a language switch.
  const passwordSchema = useMemo(() => makePasswordSchema(t), [t])

  // Only resets on the way in, so the form keeps its values while it slides out.
  useEffect(() => {
    if (!isOpen) return
    if (user) {
      setFormData({
        username: user.username,
        email: user.email,
        full_name: user.full_name || '',
        password: '',
        confirmPassword: '',
        is_admin: user.is_admin,
        is_active: user.is_active,
        relationship: user.relationship || '',
        relationship_custom: user.relationship_custom || '',
      })
    } else {
      setFormData({
        username: '',
        email: '',
        full_name: '',
        password: '',
        confirmPassword: '',
        is_admin: false,
        is_active: true,
        relationship: '',
        relationship_custom: '',
      })
    }
    setErrors({})
    setTwoFactorOpen(false)
    setTwoFactor(null)
  }, [user, isOpen])

  // Loaded only when the admin opens this section, so editing a name or
  // password doesn't pay for a request whose answer isn't on screen yet.
  const loadTwoFactor = async () => {
    if (!user) return
    setTwoFactorOpen(true)
    setTwoFactorLoading(true)
    try {
      const response = await api.get(`/auth/users/${user.id}/2fa`)
      setTwoFactor(response.data)
    } catch {
      setTwoFactor(null)
    } finally {
      setTwoFactorLoading(false)
    }
  }

  const resetTwoFactor = async () => {
    if (!user) return
    if (!(await confirm({
      message: t('modal.resetTwoFactorConfirm', { username: user.username }),
      confirmLabel: t('modal.resetTwoFactor'),
      tone: 'danger',
    }))) return
    setTwoFactorResetting(true)
    try {
      await api.post(`/auth/users/${user.id}/2fa/reset`)
      setTwoFactor((current) =>
        current ? { ...current, enabled: false, recovery_codes_remaining: 0 } : current,
      )
      // The secrets warning may name this account, so it reads again.
      void queryClient.invalidateQueries({ queryKey: SECRETS_STATUS_QUERY_KEY })
      toast.success(t('modal.resetTwoFactorSuccess'))
    } catch (err) {
      toast.error(getActionErrorMessage(err, t('modal.resetTwoFactorAction')))
    } finally {
      setTwoFactorResetting(false)
    }
  }

  const handleSubmit = async (e: SyntheticEvent<HTMLFormElement>) => {
    e.preventDefault()
    setErrors({})

    const validationErrors: Record<string, string> = {}

    // Validate password if provided (required for create, optional for edit)
    if (!isEditMode || formData.password) {
      try {
        passwordSchema.parse(formData.password)
      } catch (err) {
        // Zod 4.4.3's ZodError has no `.errors` property at all (only
        // `.issues` — `.errors` was a v3-only alias this codebase never ran
        // against), so reading `.errors` here always returned `undefined`
        // and this always fell through to the generic fallback message.
        const error = err as { issues?: Array<{ message: string }> }
        validationErrors.password =
          error.issues?.[0]?.message || t('common:validation.password.invalid')
      }

      if (formData.password !== formData.confirmPassword) {
        validationErrors.confirmPassword = t('common:validation.password.mismatch')
      }
    }

    if (Object.keys(validationErrors).length > 0) {
      setErrors(validationErrors)
      return
    }

    setLoading(true)

    try {
      if (isEditMode) {
        // The IdP resets an SSO user's name on every sign-in, so it isn't sent.
        // Nothing syncs their email, so an admin can change it. It's only sent
        // when changed, since the IdP's address can be one the server's email
        // check refuses (admin@localhost), and that would block every save.
        const emailChanged = formData.email !== user.email
        await api.put(`/auth/users/${user.id}`, {
          ...((!isOidc || emailChanged) && { email: formData.email }),
          ...(!isOidc && { full_name: formData.full_name || null }),
          is_active: formData.is_active,
          is_admin: formData.is_admin,
          relationship: formData.relationship || null,
          relationship_custom: formData.relationship === 'other' ? formData.relationship_custom || null : null,
        })

        // Update password separately if provided (never for OIDC)
        if (!isOidc && formData.password) {
          await api.put(`/auth/users/${user.id}/password`, {
            new_password: formData.password,
          })
        }

        toast.success(t('modal.userUpdated'))
      } else {
        // Create user
        const response = await api.post('/auth/users', {
          username: formData.username,
          email: formData.email,
          full_name: formData.full_name || null,
          password: formData.password,
          relationship: formData.relationship || null,
          relationship_custom: formData.relationship === 'other' ? formData.relationship_custom || null : null,
        })

        const newUserId = response.data.id

        // Activate and set admin if needed
        if (formData.is_active || formData.is_admin) {
          await api.put(`/auth/users/${newUserId}`, {
            is_active: formData.is_active,
            is_admin: formData.is_admin,
          })
        }

        toast.success(t('modal.userCreated'))
      }

      onSave()
      onClose()
    } catch (err) {
      const action = isEditMode ? t('modal.updateUserAction') : t('modal.createUserAction')
      toast.error(getActionErrorMessage(err, action))
    } finally {
      setLoading(false)
    }
  }

  return (
    <Drawer
      open={isOpen}
      onClose={onClose}
      nested
      width="sm"
      title={isEditMode ? t('modal.editUser') : t('modal.addUser')}
      icon={isEditMode ? UserCog : UserPlus}
      closeLabel={t('common:close')}
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            {t('common:cancel')}
          </Button>
          <Button type="submit" form="add-edit-user-form" variant="primary" loading={loading}>
            {loading ? t('common:saving') : (isEditMode ? t('common:update') : t('common:create'))}
          </Button>
        </>
      }
    >
      <form id="add-edit-user-form" onSubmit={handleSubmit} className="space-y-4">
        {/* Username */}
        <div>
          <label className="block text-sm font-medium text-garage-text mb-1.5">
            {t('modal.username')} {!isEditMode && <span className="text-danger">*</span>}
          </label>
          <input
            type="text"
            value={formData.username}
            onChange={(e) => setFormData({ ...formData, username: e.target.value })}
            disabled={isEditMode}
            required={!isEditMode}
            className="w-full px-3 py-2 bg-garage-bg border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary disabled:opacity-50 disabled:cursor-not-allowed"
          />
        </div>

        {/* Email */}
        <div>
          <label className="block text-sm font-medium text-garage-text mb-1.5">
            {t('modal.email')} <span className="text-danger">*</span>
          </label>
          {/* The IdP's address may not pass the browser's email check, and that
              would block every save. The server still checks a changed one. */}
          <input
            type={isOidc ? 'text' : 'email'}
            value={formData.email}
            onChange={(e) => setFormData({ ...formData, email: e.target.value })}
            disabled={isSelf}
            required
            className="w-full px-3 py-2 bg-garage-bg border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary disabled:opacity-50 disabled:cursor-not-allowed"
          />
          {isSelf && (
            <p className="mt-1 text-xs text-garage-text-muted">
              {t('settings:accountSecurity.title')}: {t('settings:accountSecurity.description')}
            </p>
          )}
        </div>

        {/* Full Name */}
        <div>
          <label className="block text-sm font-medium text-garage-text mb-1.5">
            {t('modal.fullName')}
          </label>
          <input
            type="text"
            value={formData.full_name}
            onChange={(e) => setFormData({ ...formData, full_name: e.target.value })}
            disabled={isOidc}
            className="w-full px-3 py-2 bg-garage-bg border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary disabled:opacity-50 disabled:cursor-not-allowed"
          />
          {isOidc && <p className="text-xs text-garage-text-muted mt-1">{t('modal.managedByOidc')}</p>}
        </div>

        {/* Password (hidden for OIDC users and for your own account) */}
        {!isOidc && !isSelf && (
          <div>
            <label className="block text-sm font-medium text-garage-text mb-1.5">
              {t('modal.password')} {!isEditMode && <span className="text-danger">*</span>}
              {isEditMode && <span className="text-xs text-garage-text-muted ml-2">({t('modal.leaveBlankToKeep')})</span>}
            </label>
            <div className="relative">
              <input
                type={showPassword ? 'text' : 'password'}
                value={formData.password}
                onChange={(e) => setFormData({ ...formData, password: e.target.value })}
                required={!isEditMode}
                className="w-full px-3 py-2 bg-garage-bg border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary pr-10"
              />
              <button
                type="button"
                onClick={() => setShowPassword(!showPassword)}
                className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 hover:bg-garage-border rounded transition-colors"
              >
                {showPassword ? <EyeOff className="w-4 h-4 text-garage-text-muted" /> : <Eye className="w-4 h-4 text-garage-text-muted" />}
              </button>
            </div>
            {errors.password && <p className="text-sm text-danger mt-1">{errors.password}</p>}
          </div>
        )}

        {/* Confirm Password (hidden for OIDC users and for your own account) */}
        {!isOidc && !isSelf && (!isEditMode || formData.password) && (
          <div>
            <label className="block text-sm font-medium text-garage-text mb-1.5">
              {t('modal.confirmPassword')} <span className="text-danger">*</span>
            </label>
            <div className="relative">
              <input
                type={showConfirmPassword ? 'text' : 'password'}
                value={formData.confirmPassword}
                onChange={(e) => setFormData({ ...formData, confirmPassword: e.target.value })}
                required
                className="w-full px-3 py-2 bg-garage-bg border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary pr-10"
              />
              <button
                type="button"
                onClick={() => setShowConfirmPassword(!showConfirmPassword)}
                className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 hover:bg-garage-border rounded transition-colors"
              >
                {showConfirmPassword ? <EyeOff className="w-4 h-4 text-garage-text-muted" /> : <Eye className="w-4 h-4 text-garage-text-muted" />}
              </button>
            </div>
            {errors.confirmPassword && <p className="text-sm text-danger mt-1">{errors.confirmPassword}</p>}
          </div>
        )}

        {/* Relationship */}
        <div>
          <label className="block text-sm font-medium text-garage-text mb-1.5">
            {t('modal.relationship')}
          </label>
          <Select
            value={formData.relationship}
            onChange={(e) => setFormData({ ...formData, relationship: e.target.value, relationship_custom: e.target.value !== 'other' ? '' : formData.relationship_custom })}
            placeholder={t('common:none')}
            options={RELATIONSHIP_PRESETS.map((preset) => ({ value: preset.value, label: t(preset.labelKey) }))}
          />
          <p className="text-xs text-garage-text-muted mt-1">
            {t('modal.relationshipHint')}
          </p>
        </div>

        {/* Custom Relationship (only when "Other" is selected) */}
        {formData.relationship === 'other' && (
          <div>
            <label className="block text-sm font-medium text-garage-text mb-1.5">
              {t('modal.customRelationship')}
            </label>
            <input
              type="text"
              value={formData.relationship_custom}
              onChange={(e) => setFormData({ ...formData, relationship_custom: e.target.value })}
              placeholder="e.g., Roommate, Neighbor, Coworker"
              maxLength={100}
              className="w-full px-3 py-2 bg-garage-bg border border-garage-border rounded-lg text-garage-text focus:outline-none focus:ring-2 focus:ring-primary"
            />
          </div>
        )}

        {/* Role */}
        <div>
          <label className="block text-sm font-medium text-garage-text mb-1.5">
            {t('modal.role')}
          </label>
          <Select
            value={formData.is_admin ? 'admin' : 'user'}
            onChange={(e) => setFormData({ ...formData, is_admin: e.target.value === 'admin' })}
            disabled={isSelfLastActiveAdmin}
            options={[
              { value: 'user', label: t('common:user') },
              { value: 'admin', label: t('common:admin') },
            ]}
          />
          {isSelfLastActiveAdmin && (
            <p className="text-xs text-warning mt-1">{t('modal.lastActiveAdminWarning')}</p>
          )}
        </div>

        {/* Active Status */}
        <div>
          <label className={`flex items-center gap-3 ${isLastActiveAdmin ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
            <input
              type="checkbox"
              checked={formData.is_active}
              onChange={(e) => setFormData({ ...formData, is_active: e.target.checked })}
              disabled={isLastActiveAdmin}
              className="w-4 h-4 accent-(--accent-solid) bg-garage-bg border-garage-border rounded focus:ring-primary focus:ring-2 disabled:opacity-50 disabled:cursor-not-allowed"
            />
            <span className="text-sm font-medium text-garage-text">
              {t('modal.activeUser')}
            </span>
          </label>
          <p className="mt-1 ml-7 text-sm text-garage-text-muted">
            {t('modal.inactiveUsersCannotLogin')}
          </p>
          {isLastActiveAdmin && (
            <p className="mt-1 ml-7 text-xs text-warning">{t('modal.lastActiveAdminDisableWarning')}</p>
          )}
        </div>

        {/* Local two-factor status (fetched only when opened) */}
        {isEditMode && user && user.id !== currentUserId && (
          <div>
            <button
              type="button"
              onClick={() => void loadTwoFactor()}
              disabled={twoFactorLoading || twoFactorResetting}
              className="rounded-lg border border-garage-border px-3 py-2 text-sm text-garage-text hover:bg-garage-bg disabled:opacity-50"
            >
              {twoFactorLoading ? t('modal.twoFactorChecking') : t('modal.manageTwoFactor')}
            </button>
            {twoFactorOpen && !twoFactorLoading && (
              twoFactor?.available ? (
                <div className="mt-3">
                  <div className="mb-1.5 text-sm font-medium text-garage-text">
                    {t('modal.twoFactorStatusLabel')}
                  </div>
                  <p className="text-sm text-garage-text-muted">
                    {twoFactor.enabled
                      ? t('modal.twoFactorEnabled')
                      : t('modal.twoFactorNotEnabled')}
                  </p>
                  {twoFactor.enabled && (
                    <button
                      type="button"
                      onClick={() => void resetTwoFactor()}
                      disabled={twoFactorResetting || loading}
                      className="mt-2 rounded-lg border border-danger-500/50 px-3 py-2 text-xs font-medium text-danger-500 hover:bg-danger-500/10 disabled:opacity-50"
                    >
                      {twoFactorResetting
                        ? t('common:saving')
                        : t('modal.resetTwoFactor')}
                    </button>
                  )}
                </div>
              ) : (
                <p className="mt-2 text-xs text-garage-text-muted">
                  {t('modal.twoFactorUnavailable')}
                </p>
              )
            )}
          </div>
        )}

        {/* OIDC Badge */}
        {isOidc && (
          <div className="p-3 bg-warning/10 border border-warning/30 rounded-lg">
            <p className="text-sm text-garage-text">
              <strong>{t('modal.oidcUser')}</strong> - {t('modal.oidcUserDescriptionEditable', { provider: user?.oidc_provider || t('modal.externalProvider') })}
            </p>
          </div>
        )}
      </form>
    </Drawer>
  )
}
