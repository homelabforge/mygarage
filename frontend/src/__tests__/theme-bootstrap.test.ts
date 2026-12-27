import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { runInNewContext } from 'node:vm'
import { describe, expect, it, vi } from 'vitest'

const indexHtml = readFileSync(resolve(__dirname, '../../index.html'), 'utf8')
const script = indexHtml.match(/<script>([\s\S]+?)<\/script>/)?.[1]
if (!script) throw new Error('Missing pre-paint theme script in index.html')

describe('pre-paint theme bootstrap', () => {
  it.each([
    { stored: 'system', deviceDark: false, expected: 'light' },
    { stored: 'system', deviceDark: true, expected: 'dark' },
    { stored: 'light', deviceDark: true, expected: 'light' },
    { stored: 'dark', deviceDark: false, expected: 'dark' },
    { stored: null, deviceDark: false, expected: 'dark' },
  ])('applies $expected for $stored with deviceDark=$deviceDark before React mounts', ({ stored, deviceDark, expected }) => {
    const entry = document.implementation.createHTMLDocument()
    const meta = entry.createElement('meta')
    meta.setAttribute('name', 'theme-color')
    entry.head.appendChild(meta)
    const matchMedia = vi.fn(() => ({ matches: deviceDark }))
    runInNewContext(script, {
      window: { matchMedia },
      document: entry,
      localStorage: { getItem: (key: string) => key === 'theme' ? stored : null },
    })
    expect(entry.documentElement.className).toBe(expected)
    expect(meta.content).toBe(expected === 'light' ? '#ffffff' : '#0b0e13')
    expect(entry.documentElement.style.getPropertyValue('--accent-fg')).toBe(expected === 'light' ? '#1d4ed8' : '#7aa8ff')
    if (stored === 'system') expect(matchMedia).toHaveBeenCalledWith('(prefers-color-scheme: dark)')
    else expect(matchMedia).not.toHaveBeenCalled()
  })
})
