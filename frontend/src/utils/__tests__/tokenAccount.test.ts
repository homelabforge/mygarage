import { describe, expect, it } from 'vitest'
import { tokenAccount } from '../tokenAccount'

// What the backend signs, minus a real signature: header.payload.signature.
function jwt(payload: unknown): string {
  const encode = (value: unknown): string =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  return `${encode({ alg: 'HS256', typ: 'JWT' })}.${encode(payload)}.sig`
}

describe('tokenAccount', () => {
  it('reads the account id out of the subject', () => {
    expect(tokenAccount(jwt({ sub: '42', exp: 1 }))).toBe(42)
    expect(tokenAccount(jwt({ sub: 7 }))).toBe(7)
  })

  it('handles base64url characters and missing padding', () => {
    // A name long and odd enough to need both '-'/'_' and padding fixes.
    const token = jwt({ sub: '1234', name: '??>>~~ÿþ', pad: 'xy' })
    expect(token.split('.')[1]).toMatch(/[-_]/)
    expect(tokenAccount(token)).toBe(1234)
  })

  it.each([
    ['not a string', 123],
    ['no payload', 'abc'],
    ['garbage payload', 'a.!!!.c'],
    ['payload not JSON', `a.${btoa('nope')}.c`],
    ['no sub', jwt({ name: 'x' })],
    ['empty sub', jwt({ sub: '' })],
    ['sub not a number', jwt({ sub: 'alice' })],
    ['sub a fraction', jwt({ sub: '1.5' })],
    ['null payload', jwt(null)],
  ])('is null for %s', (_label, token) => {
    expect(tokenAccount(token)).toBeNull()
  })
})
