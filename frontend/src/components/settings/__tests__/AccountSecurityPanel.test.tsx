import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { renderWithQueryClient } from '@/__tests__/queryClient'
import { SECRETS_STATUS_QUERY_KEY } from '@/hooks/queries/useSecretsStatus'

const apiPost = vi.hoisted(() => vi.fn())
const apiPut = vi.hoisted(() => vi.fn())
const applySaved = vi.hoisted(() => vi.fn())

vi.mock('@/services/api', () => ({
  default: { post: apiPost, put: apiPut },
}))

vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, username: 'alice', email: 'alice@example.com' },
    applySaved,
  }),
}))

import AccountSecurityPanel, { type TwoFactorStatus } from '../AccountSecurityPanel'

const OFF: TwoFactorStatus = {
  available: true,
  enabled: false,
  required: false,
  recovery_codes_remaining: 0,
}

beforeEach(() => {
  apiPost.mockReset()
  apiPut.mockReset()
  applySaved.mockReset()
})

describe('AccountSecurityPanel', () => {
  it('enrolls with a password and one code, then shows recovery codes once', async () => {
    const refresh = vi.fn()
    apiPost
      .mockResolvedValueOnce({
        data: { secret: 'SECRET', otpauth_uri: 'otpauth://totp/MyGarage:alice' },
      })
      .mockResolvedValueOnce({ data: { recovery_codes: ['AAAA-BBBB-CCCC-DDDD'] } })
    renderWithQueryClient(<AccountSecurityPanel status={OFF} onStatusChanged={refresh} />)

    fireEvent.change(screen.getByLabelText('accountSecurity.currentPassword'), {
      target: { value: 'current-password' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'accountSecurity.enable' }))

    expect(await screen.findByText('SECRET')).toBeInTheDocument()
    expect(apiPost).toHaveBeenNthCalledWith(1, '/auth/2fa/setup', {
      current_password: 'current-password',
    })
    fireEvent.change(screen.getByLabelText('accountSecurity.codeLabel'), {
      target: { value: '123456' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'accountSecurity.confirm' }))

    expect(await screen.findByText('AAAA-BBBB-CCCC-DDDD')).toBeInTheDocument()
    expect(apiPost).toHaveBeenNthCalledWith(2, '/auth/2fa/setup/confirm', {
      code: '123456',
    })
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('does not offer to disable a policy-required factor', () => {
    renderWithQueryClient(
      <AccountSecurityPanel
        status={{ available: true, enabled: true, required: true, recovery_codes_remaining: 8 }}
        onStatusChanged={vi.fn()}
      />,
    )

    expect(screen.getByText('accountSecurity.required')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'accountSecurity.disable' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'accountSecurity.regenerate' })).toBeInTheDocument()
  })

  it('requires the password and a code when changing email with 2FA on', async () => {
    apiPut.mockResolvedValueOnce({ data: { id: 1, username: 'alice', email: 'new@example.com' } })
    renderWithQueryClient(
      <AccountSecurityPanel
        status={{ available: true, enabled: true, required: false, recovery_codes_remaining: 10 }}
        onStatusChanged={vi.fn()}
      />,
    )

    fireEvent.change(screen.getByLabelText('accountSecurity.emailLabel'), {
      target: { value: 'new@example.com' },
    })
    fireEvent.change(screen.getByLabelText('accountSecurity.currentPassword'), {
      target: { value: 'current-password' },
    })
    fireEvent.change(screen.getByLabelText('accountSecurity.codeLabel'), {
      target: { value: '123456' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'accountSecurity.updateEmail' }))

    await waitFor(() =>
      expect(apiPut).toHaveBeenCalledWith('/auth/me', {
        email: 'new@example.com',
        current_password: 'current-password',
        two_factor_code: '123456',
      }),
    )
    expect(applySaved).toHaveBeenCalledWith(
      { id: 1, username: 'alice', email: 'new@example.com' },
      'email',
    )
  })

  it('signs out the other browser sessions', async () => {
    apiPost.mockResolvedValueOnce({ data: { revoked: 3 } })
    renderWithQueryClient(<AccountSecurityPanel status={OFF} onStatusChanged={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: 'accountSecurity.signOutOthers' }))

    await waitFor(() => expect(apiPost).toHaveBeenCalledWith('/auth/sessions/revoke-others'))
    expect(await screen.findByText('accountSecurity.sessionsRevoked')).toBeInTheDocument()
  })

  it('refreshes the secrets warning after turning two-factor off', async () => {
    apiPost.mockResolvedValueOnce({ data: {} })
    const { client, container } = renderWithQueryClient(
      <AccountSecurityPanel
        status={{ available: true, enabled: true, required: false, recovery_codes_remaining: 10 }}
        onStatusChanged={vi.fn()}
      />,
    )
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    // The email form has its own password and code fields, so these go by id.
    const field = (id: string): Element => {
      const input = container.querySelector(`#${id}`)
      if (!input) throw new Error(`no #${id}`)
      return input
    }

    fireEvent.click(screen.getByRole('button', { name: 'accountSecurity.disable' }))
    fireEvent.change(field('account-security-manage-password'), {
      target: { value: 'current-password' },
    })
    fireEvent.change(field('account-security-manage-code'), { target: { value: '123456' } })
    fireEvent.click(screen.getByRole('button', { name: 'accountSecurity.actions.disable' }))

    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith('/auth/2fa/disable', {
        current_password: 'current-password',
        code: '123456',
      }),
    )
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: SECRETS_STATUS_QUERY_KEY }))
  })
})
