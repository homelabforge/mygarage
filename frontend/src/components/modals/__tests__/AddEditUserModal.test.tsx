/**
 * Editing a user as an admin, SSO users included.
 *
 * Active is MyGarage's own kill switch: it's checked on every request, so
 * unticking it ends a live session at once, and the IdP never touches it. The
 * dialog used to lock it for SSO users and leave it out of the save, so an
 * admin couldn't disable one at all. The name belongs to the IdP, which sets it
 * on every sign-in. The email doesn't: nothing syncs it, so it's editable, and
 * sent only when changed.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import type { QueryClient } from '@tanstack/react-query'
import { render, screen, fireEvent, waitFor } from '../../../__tests__/test-utils'
import { renderWithQueryClient } from '@/__tests__/queryClient'
import { makeUser, type User } from '@/__tests__/factories'
import { answerConfirm } from '@/__tests__/confirmHelpers'
import { SECRETS_STATUS_QUERY_KEY } from '@/hooks/queries/useSecretsStatus'

const { put, post, get, t, i18n } = vi.hoisted(() => ({
  put: vi.fn(),
  post: vi.fn(),
  get: vi.fn(),
  // Echoes the provider, so a test can see who the SSO description names.
  t: (key: string, opts?: { provider?: string }): string =>
    opts?.provider ? `${key} ${opts.provider}` : key,
  i18n: { language: 'en', changeLanguage: (): Promise<void> => Promise.resolve() },
}))
vi.mock('@/services/api', () => ({ default: { put, post, get } }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t, i18n }),
  Trans: ({ children }: { children: ReactNode }) => children,
  initReactI18next: { type: '3rdParty', init: () => {} },
}))

import AddEditUserModal from '../AddEditUserModal'

const account = (overrides: Partial<User> = {}): User => makeUser({
  id: 7,
  username: 'dana',
  email: 'dana@example.com',
  full_name: 'Dana',
  is_active: true,
  is_admin: false,
  auth_method: 'oidc',
  oidc_provider: 'Rauthy',
  oidc_relink_until: null,
  created_at: '2026-01-01T00:00:00',
  updated_at: '2026-01-01T00:00:00',
  last_login: null,
  relationship: null,
  relationship_custom: null,
  show_on_family_dashboard: true,
  family_dashboard_order: 0,
  ...overrides,
})

// activeAdminCount defaults to 1 so every test runs with a last admin in the
// house, and only the edited user's own flags decide whether it's them.
const renderEdit = (user: User, { currentUserId = 1, activeAdminCount = 1 } = {}): QueryClient => {
  const { client } = renderWithQueryClient(
    <AddEditUserModal
      isOpen
      onClose={vi.fn()}
      onSave={vi.fn()}
      user={user}
      currentUserId={currentUserId}
      activeAdminCount={activeAdminCount}
    />,
  )
  return client
}

const activeBox = (): HTMLInputElement =>
  screen.getByRole('checkbox', { name: 'modal.activeUser' }) as HTMLInputElement

/** Saves the dialog and returns the body of the one PUT it made. */
const save = async (): Promise<Record<string, unknown>> => {
  fireEvent.click(screen.getByRole('button', { name: 'common:update' }))
  await waitFor(() => expect(put).toHaveBeenCalledTimes(1))
  const [url, body] = put.mock.calls[0] as [string, Record<string, unknown>]
  expect(url).toBe('/auth/users/7')
  return body
}

beforeEach(() => {
  vi.clearAllMocks()
  put.mockResolvedValue({ data: {} })
  post.mockResolvedValue({ data: {} })
  get.mockResolvedValue({
    data: { available: false, enabled: false, required: false, recovery_codes_remaining: 0 },
  })
})

describe('AddEditUserModal local two-factor', () => {
  it('resets another user factor after the admin confirms', async () => {
    get.mockResolvedValue({
      data: { available: true, enabled: true, required: false, recovery_codes_remaining: 8 },
    })
    const client = renderEdit(account({ auth_method: 'local' }))
    const invalidate = vi.spyOn(client, 'invalidateQueries')

    fireEvent.click(screen.getByRole('button', { name: 'modal.manageTwoFactor' }))
    expect(await screen.findByText('modal.twoFactorEnabled')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'modal.resetTwoFactor' }))
    await answerConfirm('confirm')

    await waitFor(() => expect(post).toHaveBeenCalledWith('/auth/users/7/2fa/reset'))
    // The factor may be the one the secrets warning names, so it reads again.
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: SECRETS_STATUS_QUERY_KEY }))
  })
})

describe('AddEditUserModal active status', () => {
  it('unticking Active on an SSO user saves is_active false, and no name', async () => {
    renderEdit(account())

    expect(activeBox()).toBeEnabled()
    fireEvent.click(activeBox())
    const body = await save()

    expect(body).toHaveProperty('is_active', false)
    expect(body).not.toHaveProperty('full_name')
    expect(post).not.toHaveBeenCalled()
  })

  it.each([true, false])('an untouched SSO save sends is_active as it was (%s)', async (isActive) => {
    renderEdit(account({ is_active: isActive }))

    const body = await save()

    expect(body).toHaveProperty('is_active', isActive)
  })

  it('a local user still saves email and name with Active', async () => {
    renderEdit(account({ auth_method: 'local', oidc_provider: null }))

    fireEvent.click(activeBox())
    const body = await save()

    expect(body).toMatchObject({ is_active: false, email: 'dana@example.com', full_name: 'Dana' })
  })

  it('tells SSO users what Active does, not that the IdP manages it', () => {
    renderEdit(account())
    expect(screen.getByText('modal.inactiveUsersCannotLogin')).toBeInTheDocument()
  })

  it('names the provider and says active status can be edited', () => {
    renderEdit(account())
    expect(screen.getByText('modal.oidcUserDescriptionEditable Rauthy', { exact: false })).toBeInTheDocument()
  })
})

describe('AddEditUserModal self edits', () => {
  it('locks email and password and points at account security', async () => {
    renderEdit(account({ auth_method: 'local', oidc_provider: null }), { currentUserId: 7 })

    const email = screen.getByDisplayValue('dana@example.com')
    expect(email).toBeDisabled()
    expect(
      screen.getByText(
        'settings:accountSecurity.title: settings:accountSecurity.description',
      ),
    ).toBeInTheDocument()
    expect(document.querySelector('input[type="password"]')).toBeNull()

    fireEvent.click(activeBox())
    const body = await save()
    expect(body).toHaveProperty('is_active', false)
    expect(post).not.toHaveBeenCalled()
  })
})

describe('AddEditUserModal SSO email and name', () => {
  it("lets an admin change an SSO user's email, and saves it", async () => {
    renderEdit(account())

    const email = screen.getByDisplayValue('dana@example.com')
    expect(email).toBeEnabled()
    fireEvent.change(email, { target: { value: 'dana@new.example' } })
    const body = await save()

    expect(body).toHaveProperty('email', 'dana@new.example')
    expect(body).not.toHaveProperty('full_name')
  })

  // The IdP's address can be one the server's email check refuses, so an
  // untouched save leaves it out rather than fail on it.
  it('an untouched SSO save leaves the email out', async () => {
    renderEdit(account({ email: 'admin@localhost' }))

    fireEvent.click(activeBox())
    const body = await save()

    expect(body).toHaveProperty('is_active', false)
    expect(body).not.toHaveProperty('email')
  })

  // The browser's own email check refuses addresses an IdP happily stores, and
  // a blocked submit would stop even an Active-only save.
  it("saves an SSO user whose IdP email the browser's email check refuses", async () => {
    renderEdit(account({ email: 'jörg@example.com' }))

    fireEvent.click(activeBox())
    const body = await save()

    expect(body).toHaveProperty('is_active', false)
    expect(body).not.toHaveProperty('email')
  })

  it("keeps an SSO user's name locked, with the only managed-by hint", () => {
    renderEdit(account())

    expect(screen.getByDisplayValue('Dana')).toBeDisabled()
    expect(screen.getAllByText('modal.managedByOidc')).toHaveLength(1)
  })
})

describe('AddEditUserModal last active admin', () => {
  // Someone else's card on purpose: the lock is for whoever is the last active
  // admin, not only when it's you.
  it.each(['local', 'oidc'] as const)('locks Active on the last active admin, with a hint (%s)', (authMethod) => {
    renderEdit(account({ auth_method: authMethod, is_admin: true }))

    expect(activeBox()).toBeDisabled()
    expect(screen.getByText('modal.lastActiveAdminDisableWarning')).toBeInTheDocument()
  })

  it('leaves Active open on an admin when another admin is active', () => {
    renderEdit(account({ is_admin: true }), { activeAdminCount: 2 })

    expect(activeBox()).toBeEnabled()
    expect(screen.queryByText('modal.lastActiveAdminDisableWarning')).not.toBeInTheDocument()
  })

  it('leaves Active open on a disabled admin, so it can be turned back on', () => {
    renderEdit(account({ is_admin: true, is_active: false }))

    expect(activeBox()).toBeEnabled()
    expect(screen.queryByText('modal.lastActiveAdminDisableWarning')).not.toBeInTheDocument()
  })
})

describe('AddEditUserModal drawer', () => {
  it('is a nested drawer titled for the edit, with Save in the footer', () => {
    renderEdit(account())
    expect(screen.getByRole('dialog', { name: 'modal.editUser' })).toHaveClass('z-drawer-nested')
    const update = screen.getByRole('button', { name: 'common:update' })
    expect(update.closest('footer')).not.toBeNull()
    expect(update).toHaveAttribute('form', 'add-edit-user-form')
    expect(update.closest('form')).toBeNull()
  })

  // Family nulls the user in the same render that closes this, so without the
  // latch the slide-out flashes a blank Add user form.
  it('keeps showing the edited user while it slides out', () => {
    const props = { onClose: vi.fn(), onSave: vi.fn(), currentUserId: 1, activeAdminCount: 1 }
    const { rerender } = render(<AddEditUserModal isOpen user={account()} {...props} />)
    rerender(<AddEditUserModal isOpen={false} user={null} {...props} />)

    expect(screen.getByRole('dialog', { name: 'modal.editUser' })).toBeInTheDocument()
    expect(screen.getByDisplayValue('dana@example.com')).toBeInTheDocument()
  })

  // The latch holds whoever was open, not the last real user, so an Add after
  // an Edit still slides out as Add.
  it('an Add opened after an Edit keeps the Add title while it slides out', () => {
    const props = { onClose: vi.fn(), onSave: vi.fn(), currentUserId: 1, activeAdminCount: 1 }
    const { rerender } = render(<AddEditUserModal isOpen user={account()} {...props} />)
    rerender(<AddEditUserModal isOpen={false} user={null} {...props} />)
    fireEvent.transitionEnd(screen.getByTestId('drawer'))
    expect(screen.queryByTestId('drawer')).not.toBeInTheDocument()

    rerender(<AddEditUserModal isOpen user={null} {...props} />)
    expect(screen.getByRole('dialog', { name: 'modal.addUser' })).toBeInTheDocument()
    rerender(<AddEditUserModal isOpen={false} user={null} {...props} />)

    expect(screen.getByRole('dialog', { name: 'modal.addUser' })).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: 'modal.editUser' })).not.toBeInTheDocument()
  })
})
