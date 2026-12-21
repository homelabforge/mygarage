import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { renderWithQueryClient } from '@/__tests__/queryClient'

const apiGet = vi.hoisted(() => vi.fn())
const apiPut = vi.hoisted(() => vi.fn())
const applySaved = vi.hoisted(() => vi.fn())

vi.mock('@/services/api', () => ({
  default: { get: apiGet, put: apiPut },
}))

vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    isAdmin: true,
    user: { id: 1, username: 'alice', email: 'alice@example.com' },
    applySaved,
  }),
}))

import LocalAuthModal from '../LocalAuthModal'

beforeEach(() => {
  apiGet.mockReset().mockResolvedValue({
    data: { available: true, enabled: true, required: false, recovery_codes_remaining: 10 },
  })
  apiPut.mockReset().mockResolvedValue({})
})

describe('LocalAuthModal', () => {
  it('self-service hides the family-management controls and takes its title', async () => {
    renderWithQueryClient(
      <LocalAuthModal
        isOpen
        onClose={vi.fn()}
        authEverEnabled
        userCount={2}
        users={[]}
        onShowUserManagement={vi.fn()}
        onShowAddUser={vi.fn()}
        selfService
        title="Account security"
      />,
    )

    expect(await screen.findByText('Account security')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'modal.changePassword' }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'modal.localAuth.manageUsers' }),
    ).not.toBeInTheDocument()
  })

  it('adds the factor code to a password change when 2FA is enabled', async () => {
    renderWithQueryClient(
      <LocalAuthModal
        isOpen
        onClose={vi.fn()}
        authEverEnabled
        userCount={1}
        users={[]}
        onShowUserManagement={vi.fn()}
        onShowAddUser={vi.fn()}
      />,
    )

    const code = await screen.findByLabelText('modal.localAuth.twoFactorCode')
    fireEvent.change(screen.getByPlaceholderText('modal.localAuth.enterCurrentPassword'), {
      target: { value: 'OldPassword123!' },
    })
    fireEvent.change(screen.getByPlaceholderText('modal.localAuth.enterNewPassword'), {
      target: { value: 'NewPassword123!' },
    })
    fireEvent.change(screen.getByPlaceholderText('modal.localAuth.confirmNewPasswordPlaceholder'), {
      target: { value: 'NewPassword123!' },
    })
    fireEvent.change(code, { target: { value: '123456' } })
    fireEvent.click(screen.getByRole('button', { name: 'modal.changePassword' }))

    await waitFor(() =>
      expect(apiPut).toHaveBeenCalledWith('/auth/me/password', {
        current_password: 'OldPassword123!',
        new_password: 'NewPassword123!',
        two_factor_code: '123456',
      }),
    )
  })
})
