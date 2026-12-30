import { describe, it, expect } from 'vitest'
import { scanSource } from '../../scripts/validate-hardcoded-strings'

// Fixtures go through the gate's real per-file scan (line scanner plus
// multiline scanner), so a hit can't hide in the seam between the two.
const scan = (source: string): string[] =>
  scanSource(source, 'fixture.tsx', true).map((f) => f.text)

describe('validate-hardcoded-strings: JSX text beside an {expression}', () => {
  it('flags both halves of text split by an interpolation on one line', () => {
    // The DEF tile shipped exactly this and the gate never saw it (G2c-60).
    const texts = scan('<span>Est. {u.distance.label} Left</span>\n')
    expect(texts).toContain('Est.')
    expect(texts).toContain('Left')
  })

  it('flags text sitting between two expressions on one line', () => {
    expect(scan('<p>{count} items remaining {suffix}</p>\n')).toEqual(['items remaining'])
  })

  it('counts a capitalised abbreviation with a dot as prose', () => {
    expect(scan('<span>Est. {value}</span>\n')).toEqual(['Est.'])
  })

  // Guards: these pass on main too. Mutations that turn them red are in
  // task-10-report.md.
  it('reports plain >text< once, not once per scanner', () => {
    expect(scan('<p>Hello there friend</p>\n')).toEqual(['Hello there friend'])
  })

  it('ignores a TS assertion after an object literal', () => {
    expect(scan('const m = ({ a: 1 } as Record<string, number>)\n')).toEqual([])
    expect(scan('const m = {\n  a: 1,\n} as Record<string, number>\n')).toEqual([])
  })

  it('ignores a satisfies clause after an object literal, as it does an assertion', () => {
    // TankGraphic's BODY tripped it: `} satisfies Record<` read as JSX text.
    expect(scan('const m = ({ a: 1 } satisfies Record<string, number>)\n')).toEqual([])
    expect(scan('const m = {\n  a: 1,\n} satisfies Record<string, { x: number }>\n')).toEqual([])
    // Guards: prose reading "satisfies Something" is still prose.
    expect(scan('<p>{name} satisfies Owner {suffix}</p>\n')).toEqual(['satisfies Owner'])
    expect(scan('<p>{name} satisfies Owner<b>x</b></p>\n')).toEqual(['satisfies Owner'])
  })

  it('keeps prose that happens to read "as Something" after an expression', () => {
    expect(scan('<p>Signed in {name} as Owner</p>\n')).toEqual(['Signed in', 'as Owner'])
  })

  it('still honours i18n-exempt on the line above', () => {
    expect(scan('// i18n-exempt\n<span>Est. {x} Left</span>\n')).toEqual([])
  })

  it('only skips "as Type<" when the whole segment is the type', () => {
    // The `} as X` filter looked at the start of the segment only, so this prose went unseen.
    expect(scan('<p>{name} as Owner {suffix}</p>\n')).toEqual(['as Owner'])
    expect(scan('<p>{name} as Owner of this car<b>x</b></p>\n')).toEqual(['as Owner of this car'])
    expect(scan('<p>{name} as Owner<br />now</p>\n')).toEqual(['as Owner'])
  })

  it('a tag right after "as Name" is a tag, not a generic, when text follows its >', () => {
    // `Owner<b>` is byte for byte `Foo<Bar>`; only what comes after the `>` tells them apart.
    expect(scan('<p>{name} as Owner<b>x</b></p>\n')).toEqual(['as Owner'])
    // Guards: still a generic when the `>` ends the line or code carries on.
    expect(scan('const m = ({ a: 1 } as Record<string, Array<number>>)\n')).toEqual([])
    expect(scan('const m = { a: 1 } as Record<string, number>;\n')).toEqual([])
  })

  it('a tag whose > ends the line is still a tag after "satisfies Name" or "as Name"', () => {
    // What follows the `>` can't tell them apart here: a newline follows a
    // generic's `>` and a wrapped tag's alike. Only the parse can.
    expect(scan('<p>{name} satisfies Owner<b>\n{suffix}</b></p>\n')).toEqual(['satisfies Owner'])
    expect(scan('<p>{name} as Owner<b>\n{suffix}</b></p>\n')).toEqual(['as Owner'])
    // Guard: a type that wraps the same way is still a type.
    expect(scan('const m = {\n  a: 1,\n} satisfies Record<\n  string,\n  number\n>\n')).toEqual([])
  })

  it('a one-line segment beside a brace honours i18n-exempt only on its line or the one above', () => {
    // It got the multiline scanner's 200-character look-back, so a marker three lines up hid it.
    expect(scan('// i18n-exempt\n<b>Brand</b>\n<i>x</i>\n<span>Est. {x} Left</span>\n')).toEqual(['Est.', 'Left'])
    expect(scan('<span>Est. {x} Left</span> {/* i18n-exempt */}\n')).toEqual([])
  })
})
