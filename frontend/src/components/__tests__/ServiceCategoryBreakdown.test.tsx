// The vehicle Analytics page's service cost by category card.

import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'USD', locale: 'en-US' }),
}))

import ServiceCategoryBreakdown from '../ServiceCategoryBreakdown'

describe('ServiceCategoryBreakdown', () => {
  it('lists each category with its amount, in the order the API sends', () => {
    render(
      <ServiceCategoryBreakdown
        rows={[
          { category: 'Maintenance', amount: '900.00' },
          { category: 'Upgrades', amount: '300.00' },
        ]}
      />
    )
    const rows = screen.getAllByTestId('service-category-row')
    expect(rows.map((r) => r.getAttribute('data-category'))).toEqual(['Maintenance', 'Upgrades'])
    // A screen reader hears a list of two.
    expect(screen.getAllByRole('listitem')).toEqual(rows)
    expect(rows[1]).toHaveTextContent('Upgrades')
    expect(rows[1]).toHaveTextContent(/300/)
  })

  it('shows a negative amount with its sign and never a negative bar width', () => {
    render(
      <ServiceCategoryBreakdown
        rows={[
          { category: 'Maintenance', amount: '15.00' },
          { category: 'Upgrades', amount: '-10.00' },
        ]}
      />
    )
    const upgrades = screen.getAllByTestId('service-category-row')[1]
    expect(upgrades).toHaveTextContent(/-|−/)
    expect(upgrades.querySelector('[data-testid="service-category-bar"]')).toHaveStyle({ width: `${(10 / 15) * 100}%` })
  })

  it('gives a tiny amount a 2% bar so it still shows', () => {
    render(
      <ServiceCategoryBreakdown
        rows={[
          { category: 'Maintenance', amount: '1000.00' },
          { category: 'Upgrades', amount: '0.20' },
        ]}
      />
    )
    const upgrades = screen.getAllByTestId('service-category-row')[1]
    expect(upgrades.querySelector('[data-testid="service-category-bar"]')).toHaveStyle({ width: '2%' })
  })

  it('renders nothing for an empty list', () => {
    const { container } = render(<ServiceCategoryBreakdown rows={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing when the field is missing (a copy cached before it existed)', () => {
    const { container } = render(<ServiceCategoryBreakdown rows={undefined} />)
    expect(container).toBeEmptyDOMElement()
  })
})
