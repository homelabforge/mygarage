import { request as apiRequest, type APIRequestContext } from '@playwright/test'

import { test, expect } from './helpers/fixtures'
import { adminSessionFromStorageState, randomVin, seedLedger, type SeedLedger } from './helpers/seed'

/**
 * Quick Entry on a phone: the tire check saves through the batch endpoint and
 * lands on the Tires tab, and a deep link opens the form it names. The page
 * test mocks the drawers and the hooks, so the round trip is only seen here.
 */

const ROOT_BASE_URL = 'http://localhost:3000'
const API_BASE = `${ROOT_BASE_URL}/api`
const AUTH_FILE = './e2e/.auth/user.json'
const PHONE = { width: 390, height: 844 }

let api: APIRequestContext
let ledger: SeedLedger

test.beforeAll(async () => {
  api = await apiRequest.newContext({ baseURL: ROOT_BASE_URL })
  const admin = await adminSessionFromStorageState(api, API_BASE, AUTH_FILE)
  ledger = seedLedger(api, API_BASE, admin.headers)
})

test.afterAll(async () => {
  // A beforeAll that threw leaves these unassigned, so ?. keeps its real error.
  try {
    await ledger?.cleanup()
  } finally {
    await api?.dispose()
  }
})

/** A car of this file's own, fresh every run, deleted in afterAll. */
async function quickCar(): Promise<string> {
  return ledger.vehicle({
    vin: randomVin('FAST'),
    nickname: 'E2E Quick Rig',
    vehicle_type: 'Car',
    year: 1999,
    make: 'QuickRigMake',
    model: 'QuickRigModel',
  })
}

/** Mount a tire on each corner; returns their ids by corner. */
async function mountFour(vin: string): Promise<Record<string, number>> {
  const ids: Record<string, number> = {}
  for (const position of ['FL', 'FR', 'RL', 'RR']) {
    const tire = await ledger.post(`/vehicles/${vin}/tires/create-and-mount`, {
      vin,
      position,
      brand: `E2E QE ${position}`,
      tread_depth_mm: 8,
      mounted_on: '2026-04-01',
    })
    ids[position] = tire.id as number
  }
  return ids
}

test.describe('Quick Entry', () => {
  test('a tire check on a phone saves both typed pressures to the Tires tab', async ({ page }) => {
    const vin = await quickCar()
    const ids = await mountFour(vin)

    await page.setViewportSize(PHONE)
    await page.goto('/quick-entry')
    await page.getByRole('combobox').selectOption(vin)
    await page.getByRole('button', { name: /^Tire Check/ }).click()

    const drawer = page.getByRole('dialog', { name: 'Tire check' })
    await expect(drawer).toBeVisible({ timeout: 15000 })
    await drawer.locator(`#tire-check-${ids.FL}-pressure`).fill('36')
    await drawer.locator(`#tire-check-${ids.RR}-pressure`).fill('41')
    await drawer.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Tire check saved')).toBeVisible()
    await expect(drawer).toBeHidden()

    // Each typed corner shows its own pressure; a corner left blank stays unread.
    await page.goto(`/vehicles/${vin}?tab=tires`)
    const pressureOf = (corner: string) =>
      page.locator('.rounded-card', { hasText: `E2E QE ${corner}` }).first().locator('dt:text-is("Pressure") + dd')
    await expect(pressureOf('FL')).toHaveText(/^36(\.0+)?\s/, { timeout: 15000 })
    await expect(pressureOf('RR')).toHaveText(/^41(\.0+)?\s/)
    await expect(pressureOf('FR')).toHaveText('—')
  })

  test('a note deep link opens the note form for that vehicle', async ({ page }) => {
    const vin = await quickCar()

    await page.setViewportSize(PHONE)
    await page.goto(`/quick-entry?action=note&vin=${vin}`)
    await expect(page.getByRole('dialog', { name: 'Add Note' })).toBeVisible({ timeout: 15000 })
  })
})
