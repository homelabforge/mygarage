/**
 * The auth check's loading screen is up on ProtectedRoute's first render, so it
 * says "loading" through the app's status region instead of being one itself.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import StatusAnnouncer from '../StatusAnnouncer'
import { announcer } from '../../__tests__/statusAnnouncer'

const auth = vi.hoisted(() => ({
  value: { isAuthenticated: false, loading: true, authMode: 'local' },
}))
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => auth.value }))

import ProtectedRoute from '../ProtectedRoute'

function tree(): React.JSX.Element {
  return (
    <>
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route element={<ProtectedRoute />}>
            <Route path="/" element={<div>home</div>} />
          </Route>
          <Route path="/login" element={<div>login page</div>} />
        </Routes>
      </MemoryRouter>
      <StatusAnnouncer />
    </>
  )
}

beforeEach(() => {
  auth.value = { isAuthenticated: false, loading: true, authMode: 'local' }
})

describe('ProtectedRoute loading', () => {
  it('says it is loading through the status region, and nothing once auth is in', () => {
    const { container, rerender } = render(tree())
    const region = announcer()
    expect(region.textContent).toBe('protectedRoute.loadingAriaLabel')
    // The screen keeps its spinner and text, but isn't a status region itself.
    expect(within(container).getByText('loading')).toBeInTheDocument()
    expect(within(container).queryByRole('status')).not.toBeInTheDocument()

    auth.value = { isAuthenticated: true, loading: false, authMode: 'local' }
    rerender(tree())
    expect(screen.getByText('home')).toBeInTheDocument()
    expect(announcer()).toBe(region)
    expect(region).toBeEmptyDOMElement()
  })
})
