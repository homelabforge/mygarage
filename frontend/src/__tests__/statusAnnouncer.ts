import { expect } from 'vitest'

/**
 * The app-wide announcer's region. StatusAnnouncer portals it straight onto
 * body, so it's the one role="status" element sitting directly under body.
 */
export function announcer(): HTMLElement {
  const regions = Array.from(document.body.children).filter((el) => el.getAttribute('role') === 'status')
  expect(regions).toHaveLength(1)
  return regions[0] as HTMLElement
}
