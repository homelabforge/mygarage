import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { entryForAction } from '../pages/QuickEntry'

// The PWA's long-press shortcuts open Quick Entry by deep link. A shortcut whose
// action Quick Entry doesn't know just lands on the bare page.
interface Shortcut {
  name: string
  url: string
}

const manifest = JSON.parse(readFileSync(resolve(__dirname, '../../public/manifest.json'), 'utf-8')) as {
  shortcuts: Shortcut[]
}

const linkOf = (shortcut: Shortcut): URL => new URL(shortcut.url, 'https://garage.example/')

/** What Quick Entry opens for this shortcut. */
const entryOf = (shortcut: Shortcut): string | undefined => entryForAction(linkOf(shortcut).searchParams.get('action'))

describe('PWA manifest shortcuts', () => {
  it("every shortcut's action is an alias Quick Entry knows", () => {
    expect(manifest.shortcuts.length).toBeGreaterThan(0)
    for (const shortcut of manifest.shortcuts) {
      expect(linkOf(shortcut).pathname, shortcut.name).toBe('/quick-entry')
      expect(entryOf(shortcut), shortcut.name).toBeDefined()
    }
  })

  it('offers a tire check shortcut', () => {
    expect(manifest.shortcuts.map(entryOf)).toContain('tires')
  })

  it('lists them most used first, with none for engine hours', () => {
    // A launcher that shows fewer drops the last. Hours is for hour-meter vehicles
    // only, which a home-screen list can't tell apart; Quick Entry offers it to them.
    expect(manifest.shortcuts.map(entryOf)).toEqual(['fuel', 'tires', 'odometer', 'service'])
  })
})
