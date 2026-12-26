import { describe, expect, it } from 'vitest'
import { grossFromNet, lineGross, netFromGross, pricePerLitre, pumpTotal, rebateOverGross, sumCents, sumLitres } from '../fuelLineMoney'

// R29's anchors: every line and summary amount is worked in exact decimals, half up like the server.
describe('fuelLineMoney', () => {
  it('a pump total is the display volume times the display price, half up to cents', () => {
    expect(pumpTotal(4.5, 3.019)).toBe(13.59)
    expect(pumpTotal(6, 3.019)).toBe(18.11)
    expect(pumpTotal(7, 3.019)).toBe(21.13)
  })

  it('half a cent rounds up where float toFixed rounds it down', () => {
    expect((1 * 1.005).toFixed(2)).toBe('1.00')
    expect(pumpTotal(1, 1.005)).toBe(1.01)
  })

  it('a typed amount counts to six places, as typed', () => {
    expect(pumpTotal('10', '1.2')).toBe(12)
    expect(pumpTotal(0.0000005, 1)).toBe(0)
  })

  it('cents add up exactly', () => {
    expect(0.1 + 0.2).not.toBe(0.3)
    expect(sumCents([0.1, 0.2])).toBe(0.3)
    expect(sumCents([60, 12])).toBe(72)
    expect(sumCents([])).toBe(0)
  })

  it("a line's gross is its total, else its pump total, else nothing", () => {
    expect(lineGross({ liters: 10, price_per_unit: 2.5, cost: 24 })).toBe(24)
    expect(lineGross({ liters: 4.5, price_per_unit: 3.019 })).toBe(13.59)
    expect(lineGross({ liters: 0, price_per_unit: 0, cost: 0 })).toBe(0)
    expect(lineGross({ liters: 10 })).toBeUndefined()
    expect(lineGross(undefined)).toBeUndefined()
    // A box that failed its own check holds a symbol, which counts as empty.
    expect(lineGross({ liters: 10, price_per_unit: 2.5, cost: Symbol('invalid') })).toBe(25)
  })

  it('the gross puts the rebate back on the net', () => {
    expect(grossFromNet(58, 2)).toBe(60)
    expect(grossFromNet(58, null)).toBe(58)
    expect(grossFromNet(58, undefined)).toBe(58)
  })

  it('the net takes the rebate off the gross and never goes below 0, like totalFor', () => {
    expect(netFromGross(25, 30)).toBe(0)
    expect(netFromGross(72, 5)).toBe(67)
    expect(netFromGross(60, 5)).toBe(55)
    expect(netFromGross(12, null)).toBe(12)
  })

  it('litres add up at the wire scale', () => {
    expect(17.034 + 10.001).not.toBe(27.035)
    expect(sumLitres([17.034, 10.001])).toBe(27.035)
    expect(sumLitres([26.498, 17.034])).toBe(43.532)
  })

  it('the price per litre is the gross over the litres, half up to the stored four places', () => {
    // R6's anchors: 72.00 over 50.000 L stores 1.4400, 20.02 over 10.000 L stores 2.0020.
    expect(pricePerLitre(72, 50)).toBe(1.44)
    expect(pricePerLitre(20.02, 10)).toBe(2.002)
    expect(pricePerLitre(1, 3)).toBe(0.3333)
    expect(pricePerLitre(2, 3)).toBe(0.6667)
    expect(pricePerLitre(21.13, 7)).toBe(3.0186)
  })

  it('no litres means no price', () => {
    expect(pricePerLitre(10, 0)).toBeUndefined()
  })
})

// C-M2: the server rounds the rebate half up to cents before it takes it off the gross.
describe('rebateOverGross', () => {
  it('compares in cents, the rebate half up, as the server settles it', () => {
    expect(rebateOverGross(72, 72.004)).toBe(false)
    expect(rebateOverGross(72, 72.005)).toBe(true)
    expect(rebateOverGross(72, 72)).toBe(false)
    expect(rebateOverGross(72, 72.01)).toBe(true)
    expect(rebateOverGross('13.59', '13.59')).toBe(false)
  })
})
