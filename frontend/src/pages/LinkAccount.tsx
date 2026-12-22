import { useState, useEffect, type SyntheticEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Car, Lock, AlertCircle, Loader } from 'lucide-react'
import api, { setCSRFToken } from '../services/api'
import { resolvePostLoginRoute } from '../utils/postLoginRedirect'
import { withBase } from '../utils/basePath'
import { getActionErrorMessage, isRateLimited } from '../utils/httpErrorHandler'
import { readHashParam } from '../utils/hashParams'

export default function LinkAccount() {
  const { t } = useTranslation('common')
  const [password, setPassword] = useState('')
  const [twoFactorRequired, setTwoFactorRequired] = useState(false)
  const [twoFactorCode, setTwoFactorCode] = useState('')
  const [error, setError] = useState('')
  const [isLoading, setIsLoading] = useState(false)
  const navigate = useNavigate()
  // Read once. The effect below strips the fragment, so a re-read would find nothing.
  const [token] = useState(() => readHashParam('token'))

  // Get the token out of the address bar and history. Passing the current state
  // keeps React Router's entry intact, and a second strip is a no-op.
  useEffect(() => {
    window.history.replaceState(
      window.history.state,
      '',
      window.location.pathname + window.location.search,
    )
  }, [])

  // Redirect to login if no token
  useEffect(() => {
    if (!token) {
      navigate('/login')
    }
  }, [token, navigate])

  const handleSubmit = async (e: SyntheticEvent<HTMLFormElement>) => {
    e.preventDefault()
    setError('')

    if (!token) {
      setError(t('linkAccountPage.missingToken'))
      return
    }

    if (!password) {
      setError(t('linkAccountPage.passwordRequired'))
      return
    }

    if (twoFactorRequired && !twoFactorCode.trim()) {
      setError(t('login.twoFactor.prompt'))
      return
    }

    setIsLoading(true)

    try {
      const response = await api.post('/auth/oidc/link-account', {
        token,
        password,
        ...(twoFactorRequired ? { two_factor_code: twoFactorCode.trim() } : {}),
      })

      if (response.data.requires_two_factor) {
        setTwoFactorRequired(true)
        return
      }

      // Set CSRF token from response
      if (response.data.csrf_token) {
        setCSRFToken(response.data.csrf_token)
      }

      // Fetch user to determine mobile redirect target
      let user: { mobile_quick_entry_enabled?: boolean } = {}
      try {
        const userResponse = await api.get('/auth/me')
        user = userResponse.data
      } catch {
        // Fall back to dashboard if user fetch fails
      }

      // Full-page load, like OIDCSuccess: the link just set a new session
      // cookie, and only a fresh boot can't be raced by a read from before it.
      window.location.href = withBase(resolvePostLoginRoute(user))
    } catch (err) {
      // Same auth limit and the same sentence as the sign-in page. The lock's
      // 429 says why in its own detail.
      setError(
        isRateLimited(err)
          ? t('login.ssoError.rate_limited')
          : getActionErrorMessage(err, t('linkAccountPage.linkAction')),
      )
    } finally {
      setIsLoading(false)
    }
  }

  const handleCancel = () => {
    navigate('/login')
  }

  if (!token) {
    return null // Will redirect via useEffect
  }

  return (
    <div className="min-h-screen bg-garage-bg flex items-center justify-center px-4">
      <div className="w-full max-w-md">
        {/* Logo and Header */}
        <div className="text-center mb-8">
          <div className="flex justify-center mb-4">
            <div className="p-4 bg-primary/10 rounded-full">
              <Car className="w-12 h-12 text-(--accent-fg)" />
            </div>
          </div>
          <h1 className="text-3xl font-bold text-garage-text mb-2">
            {t('oidc.linkAccount')}
          </h1>
          <p className="text-garage-text-muted">
            {t('oidc.linkDescription')}
          </p>
        </div>

        {/* Link Account Form */}
        <div className="bg-garage-surface rounded-lg border border-garage-border p-4 sm:p-6 md:p-8">
          <form onSubmit={handleSubmit} className="space-y-6">
            {/* Error Message */}
            {error && (
              <div role="alert" className="p-4 bg-danger-500/10 border border-danger-500 rounded-lg flex items-start gap-2">
                <AlertCircle aria-hidden="true" className="w-5 h-5 text-danger-500 flex-shrink-0 mt-0.5" />
                <div className="text-sm text-danger-500">{error}</div>
              </div>
            )}

            {twoFactorRequired ? (
              <div>
                <p className="mb-3 text-sm text-garage-text-muted">{t('login.twoFactor.prompt')}</p>
                <label htmlFor="two-factor-code" className="block text-sm font-medium text-garage-text mb-2">
                  {t('login.twoFactor.codeLabel')}
                </label>
                <div className="relative">
                  <Lock className="absolute left-3 top-1/2 -translate-y-1/2 w-5 h-5 text-garage-text-muted" />
                  <input
                    id="two-factor-code"
                    type="text"
                    value={twoFactorCode}
                    onChange={(e) => setTwoFactorCode(e.target.value)}
                    className="w-full pl-10 pr-4 py-3 bg-garage-bg border border-garage-border rounded-lg text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                    autoComplete="one-time-code"
                    autoFocus
                    disabled={isLoading}
                    required
                  />
                </div>
              </div>
            ) : (
              <div>
                <label htmlFor="password" className="block text-sm font-medium text-garage-text mb-2">
                  {t('login.password')}
                </label>
                <div className="relative">
                  <Lock className="absolute left-3 top-1/2 -translate-y-1/2 w-5 h-5 text-garage-text-muted" />
                  <input
                    id="password"
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="w-full pl-10 pr-4 py-3 bg-garage-bg border border-garage-border rounded-lg text-garage-text placeholder-garage-text-muted focus:outline-none focus:ring-2 focus:ring-primary focus:border-transparent"
                    placeholder={t('linkAccountPage.passwordPlaceholder')}
                    autoComplete="current-password"
                    autoFocus
                    disabled={isLoading}
                    required
                  />
                </div>
              </div>
            )}

            {/* Buttons */}
            <div className="flex gap-3">
              <button
                type="button"
                onClick={handleCancel}
                className="flex-1 px-4 py-3 bg-garage-bg border border-garage-border text-garage-text font-medium rounded-lg hover:bg-garage-surface transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                disabled={isLoading}
              >
                {t('linkAccountPage.cancel')}
              </button>
              <button
                type="submit"
                className="flex-1 flex items-center justify-center gap-2 px-4 py-3 btn-primary font-medium rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                disabled={isLoading}
              >
                {isLoading ? (
                  <>
                    <Loader className="w-5 h-5 animate-spin" />
                    {t('linkAccountPage.linking')}
                  </>
                ) : (
                  twoFactorRequired ? t('login.twoFactor.verify') : t('oidc.linkAccount')
                )}
              </button>
            </div>

            {/* Help Text */}
            <div className="text-center text-sm text-garage-text-muted">
              <p>
                {t('linkAccountPage.forgotPassword')}{' '}
                <a
                  href={withBase('/login')}
                  className="text-(--accent-fg) hover:underline"
                >
                  {t('linkAccountPage.returnToLogin')}
                </a>
              </p>
            </div>
          </form>
        </div>
      </div>
    </div>
  )
}
