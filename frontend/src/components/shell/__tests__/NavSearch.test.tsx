import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import NavSearch from '../NavSearch'
import api from '../../../services/api'

vi.mock('../../../services/api', () => ({
  default: {
    get: vi.fn(() => Promise.resolve({ data: { results: [] } })),
  },
}))

function Where(): React.JSX.Element {
  const location = useLocation()
  return <p data-testid="where">{`${location.pathname}${location.search}`}</p>
}

describe('NavSearch', () => {
  it('is a button that opens a search drawer', () => {
    const { container } = render(
      <MemoryRouter>
        <NavSearch placeholder="search" />
      </MemoryRouter>,
    )
    expect(screen.getByRole('button', { name: 'search' })).toBeInTheDocument()
    expect(container.querySelector('input')).toBeNull()
  })

  it('opens a drawer with a search field and hint', async () => {
    render(
      <MemoryRouter>
        <NavSearch placeholder="search" />
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'search' }))
    expect(await screen.findByRole('dialog', { name: 'search' })).toBeInTheDocument()
    expect(screen.getByLabelText('searchPlaceholder')).toBeInTheDocument()
    expect(screen.getByText('searchHint')).toBeInTheDocument()
  })

  it('puts focus in the search field when the drawer opens', async () => {
    render(
      <MemoryRouter>
        <NavSearch placeholder="search" />
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'search' }))
    await screen.findByRole('dialog', { name: 'search' })
    expect(document.activeElement).toBe(screen.getByRole('searchbox', { name: 'searchPlaceholder' }))
  })

  it('forwards a band className onto the trigger', () => {
    render(
      <MemoryRouter>
        <NavSearch placeholder="search" className="hidden nav:flex" />
      </MemoryRouter>,
    )
    expect(screen.getByRole('button', { name: 'search' })).toHaveClass('hidden', 'nav:flex')
  })

  it('shows a policy hit with its own label and icon, and opens it', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      data: {
        results: [
          {
            type: 'policy',
            id: '42',
            title: 'GEICO',
            subtitle: 'GZ-48213-77',
            vin: null,
            href: '/insurance?policy=42',
          },
        ],
      },
    })
    render(
      <MemoryRouter initialEntries={['/']}>
        <NavSearch placeholder="search" />
        <Routes>
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'search' }))
    fireEvent.change(await screen.findByRole('searchbox', { name: 'searchPlaceholder' }), {
      target: { value: 'geico' },
    })

    const hit = await screen.findByRole('link', { name: /GEICO/ }, { timeout: 2000 })
    expect(within(hit).getByText('GZ-48213-77')).toBeInTheDocument()
    expect(within(hit).getByText('searchTypePolicy')).toBeInTheDocument()
    // lucide-react stamps `lucide-<name>` on each icon's svg.
    expect(hit.querySelector('.lucide-shield')).toBeInTheDocument()
    expect(hit.querySelector('.lucide-bell')).toBeNull()

    fireEvent.click(hit)
    expect(screen.getByTestId('where')).toHaveTextContent('/insurance?policy=42')
  })
})
