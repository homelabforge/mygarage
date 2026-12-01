import { describe, it, expect } from 'vitest'
import { render, screen } from '../../../__tests__/test-utils'
import ProgressMeter from '../ProgressMeter'

describe('ProgressMeter', () => {
  it('exposes its share as a named progressbar', () => {
    render(<ProgressMeter label="Oil change" percent={42.4} />)
    const bar = screen.getByRole('progressbar', { name: 'Oil change' })
    expect(bar).toHaveAttribute('aria-valuenow', '42')
    expect(bar).toHaveAttribute('aria-valuemin', '0')
    expect(bar).toHaveAttribute('aria-valuemax', '100')
  })

  it('announces the words it is given in place of the bare number', () => {
    render(<ProgressMeter label="Oil change" percent={90} valueText="1,240 mi left" />)
    expect(screen.getByRole('progressbar', { name: 'Oil change' })).toHaveAttribute(
      'aria-valuetext',
      '1,240 mi left',
    )
  })

  it('clamps past due to a full bar and below the start to an empty one', () => {
    render(
      <>
        <ProgressMeter label="Over" percent={125} />
        <ProgressMeter label="Under" percent={-10} />
      </>,
    )
    const over = screen.getByRole('progressbar', { name: 'Over' })
    const under = screen.getByRole('progressbar', { name: 'Under' })
    expect(over).toHaveAttribute('aria-valuenow', '100')
    expect(over.firstElementChild).toHaveStyle({ width: '100%' })
    expect(under).toHaveAttribute('aria-valuenow', '0')
    expect(under.firstElementChild).toHaveStyle({ width: '0%' })
  })

  it('fills in the tone it is given, accent by default', () => {
    render(
      <>
        <ProgressMeter label="Default" percent={50} />
        <ProgressMeter label="Late" percent={50} tone="danger" />
        <ProgressMeter label="Soon" percent={50} tone="warning" />
        <ProgressMeter label="Quiet" percent={50} tone="muted" />
      </>,
    )
    const fill = (name: string): Element | null =>
      screen.getByRole('progressbar', { name }).firstElementChild
    expect(fill('Default')).toHaveClass('bg-(--accent-meter)')
    expect(fill('Late')).toHaveClass('bg-danger')
    expect(fill('Soon')).toHaveClass('bg-warning')
    expect(fill('Quiet')).toHaveClass('bg-text-mute')
  })
})

describe('ProgressMeter warm', () => {
  const fill = (name: string): HTMLElement =>
    screen.getByRole('progressbar', { name }).firstElementChild as HTMLElement
  const mix = (caution: number): string =>
    `color-mix(in oklab, var(--accent-meter) ${100 - caution}%, var(--caution) ${caution}%)`

  it('stays the plain accent below halfway, then warms toward caution as it fills', () => {
    render(
      <>
        <ProgressMeter label="49" percent={49} warm />
        <ProgressMeter label="50" percent={50} warm />
        <ProgressMeter label="75" percent={75} warm />
        <ProgressMeter label="99" percent={99} warm />
        <ProgressMeter label="100" percent={100} warm />
        <ProgressMeter label="125" percent={125} warm />
      </>,
    )
    expect(fill('49')).toHaveClass('bg-(--accent-meter)')
    expect(fill('49').style.backgroundColor).toBe('')
    expect(fill('50')).toHaveClass('bg-(--accent-meter)')
    expect(fill('50').style.backgroundColor).toBe('')
    expect(fill('75').style.backgroundColor).toBe(mix(50))
    expect(fill('99').style.backgroundColor).toBe(mix(98))
    expect(fill('100').style.backgroundColor).toBe(mix(100))
    expect(fill('125').style.backgroundColor).toBe(mix(100))
  })

  it('only warms the accent tone', () => {
    render(
      <>
        <ProgressMeter label="Soon" percent={90} tone="warning" warm />
        <ProgressMeter label="Late" percent={100} tone="danger" warm />
        <ProgressMeter label="Quiet" percent={90} tone="muted" warm />
        <ProgressMeter label="Cold" percent={90} />
      </>,
    )
    expect(fill('Soon')).toHaveClass('bg-warning')
    expect(fill('Late')).toHaveClass('bg-danger')
    expect(fill('Quiet')).toHaveClass('bg-text-mute')
    expect(fill('Cold')).toHaveClass('bg-(--accent-meter)')
    for (const name of ['Soon', 'Late', 'Quiet', 'Cold']) {
      expect(fill(name).style.backgroundColor, name).toBe('')
    }
  })
})
