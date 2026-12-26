import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { toast } from 'sonner'
import { render } from '../../../__tests__/test-utils'
import { registeredFieldNames, validationError, whereA422Lands, dropQueuedOnces } from '../../../__tests__/serverErrors'
import type { InsurancePDFParseResponse, InsurancePolicy } from '../../../types/insurance'

const createMutateAsync = vi.fn().mockResolvedValue({})
const updateMutateAsync = vi.fn().mockResolvedValue({})
const replaceMutateAsync = vi.fn().mockResolvedValue({})
vi.mock('../../../hooks/queries/useInsuranceRecords', () => ({
  useCreateInsurancePolicy: () => ({ mutateAsync: createMutateAsync }),
  useUpdateInsurancePolicy: () => ({ mutateAsync: updateMutateAsync }),
  useReplaceInsurancePolicy: () => ({ mutateAsync: replaceMutateAsync }),
}))
vi.mock('../../../hooks/queries/useQuickEntryVehicles', () => ({
  useQuickEntryVehicles: () => ({
    data: [
      { vin: 'RAMVIN00000000001', nickname: 'Ram', year: 2025, make: 'Ram', model: '3500', vehicle_type: 'Truck', thumbnail_url: null },
      { vin: 'MIRAGEVIN00000002', nickname: 'Mirage', year: 2017, make: 'Mitsubishi', model: 'Mirage', vehicle_type: 'Car', thumbnail_url: null },
    ],
  }),
}))
// Mutable so the yen test can switch the currency.
const currency = vi.hoisted(() => ({ code: 'USD' }))
vi.mock('../../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: currency.code, locale: 'en-US', formatCurrency: vi.fn() }),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// #211: the country profile orders the formulas and coverages and names the
// no-claims field; the tests below set it, the others run without a country.
const profileState: {
  country: string | null
  policyTypes: string[]
  coverageKeys: string[]
  noClaims: { scheme: string; name: string; pattern: string; example: string } | null
} = { country: null, policyTypes: [], coverageKeys: [], noClaims: null }
vi.mock('../../../hooks/useInsuranceProfile', () => ({ useInsuranceProfile: () => profileState }))

// The upload dialog is its own tested unit; here it is a button that hands
// back a canned parse, so the FORM's handling of that parse is what is tested.
let cannedParse: InsurancePDFParseResponse
vi.mock('../../InsurancePDFUpload', () => ({
  default: ({ onDataExtracted }: { onDataExtracted: (parsed: InsurancePDFParseResponse) => void }) => (
    <button type="button" onClick={() => onDataExtracted(cannedParse)}>
      fake-use-parse
    </button>
  ),
}))

import PolicyForm from '../PolicyForm'

beforeEach(() => {
  vi.clearAllMocks()
  currency.code = 'USD'
})

// A rejection a failed test queued but never used mustn't reach the next one.
afterEach(dropQueuedOnces(createMutateAsync, updateMutateAsync, replaceMutateAsync))

const RAM = 'RAMVIN00000000001'
const MIRAGE = 'MIRAGEVIN00000002'

const fillPolicy = async (user: ReturnType<typeof userEvent.setup>, premium = '600') => {
  await user.type(screen.getByLabelText('insurance.provider *'), 'Progressive')
  await user.type(screen.getByLabelText('insurance.policyNumber *'), 'P-100')
  await user.type(screen.getByLabelText('common:startDate *'), '2026-01-01')
  await user.type(screen.getByLabelText('common:endDate *'), '2026-07-01')
  await user.type(screen.getByLabelText('insurance.policyPremium'), premium)
  await user.selectOptions(screen.getByLabelText('insurance.premiumFrequency'), 'Semi-Annual')
}

const addVehicle = async (user: ReturnType<typeof userEvent.setup>, vin: string, type: string, index: number) => {
  await user.selectOptions(screen.getByLabelText('insurance.addVehicle'), vin)
  await user.click(screen.getByRole('button', { name: 'common:add' }))
  await user.selectOptions(screen.getAllByLabelText('insurance.policyType *')[index], type)
}

const existing = (over: Partial<InsurancePolicy> = {}): InsurancePolicy => ({
  id: 7,
  provider: 'Progressive',
  policy_number: 'P-100',
  start_date: '2026-01-01',
  end_date: '2026-07-01',
  premium_amount: '600.00',
  premium_frequency: 'Semi-Annual',
  notes: null,
  status: 'active',
  previous_policy_id: null,
  has_successor: false,
  created_by_user_id: 1,
  created_at: null,
  fields: [{ label: 'Agent Phone', value: '555-0100' }],
  vehicles: [
    {
      id: 1, vin: RAM, vehicle_name: 'Ram', policy_type: 'Full Coverage', premium_share: '400.00',
      effective_share: '400.00', deductible: '500.00', notes: null, effective_to: null,
      coverages: [{ coverage_key: 'collision', deductible: '500.00' }],
      fields: [{ label: 'Lienholder', value: 'Ally' }], can_edit: true,
    },
    {
      id: 2, vin: MIRAGE, vehicle_name: 'Mirage', policy_type: 'Liability', premium_share: '200.00',
      effective_share: '200.00', deductible: null, no_claims_class: null, notes: null,
      effective_to: null, coverages: [], fields: [], can_edit: true,
    },
  ],
  other_vehicle_count: 0,
  can_edit: true,
  ...over,
})

describe('PolicyForm — create', () => {
  it('submits the policy with every vehicle beneath it in ONE payload', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Full Coverage', 0)
    await addVehicle(user, MIRAGE, 'Liability', 1)
    await user.type(screen.getAllByLabelText('insurance.vehicleShare')[0], '400')
    await user.type(screen.getAllByLabelText('insurance.deductible')[0], '500')

    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync).toHaveBeenCalledWith({
      provider: 'Progressive',
      policy_number: 'P-100',
      start_date: '2026-01-01',
      end_date: '2026-07-01',
      premium_amount: 600,
      premium_frequency: 'Semi-Annual',
      notes: null,
      fields: [],
      vehicles: [
        { vin: RAM, policy_type: 'Full Coverage', premium_share: 400, deductible: 500, no_claims_class: null, notes: null, coverages: [], fields: [] },
        // No share typed: null, so the backend splits what the Ram leaves.
        { vin: MIRAGE, policy_type: 'Liability', premium_share: null, deductible: null, no_claims_class: null, notes: null, coverages: [], fields: [] },
      ],
    })
    expect(updateMutateAsync).not.toHaveBeenCalled()
  })

  it('sends a coverage only once it is ticked, with the amounts typed under it', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Full Coverage', 0)

    // Unticked, a coverage shows no amounts at all: the checklist stays short.
    expect(screen.queryByLabelText('forms:insuranceCoverages.slots.premium')).not.toBeInTheDocument()

    await user.click(screen.getByLabelText('forms:insuranceCoverages.collision'))
    await user.type(screen.getByLabelText('forms:insurance.deductible', { selector: '#vehicle-0-coverage-collision-deductible' }), '500')
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    const { vehicles } = createMutateAsync.mock.calls[0][0]
    expect(vehicles[0].coverages).toEqual([
      {
        coverage_key: 'collision',
        limit_primary: null,
        limit_secondary: null,
        deductible: '500',
        premium: null,
      },
    ])
  })

  it('lets a bad amount be undone by unticking the coverage it was typed under', async () => {
    // Left behind, the hidden value keeps failing validation from a row that
    // is no longer on screen to show why the save does nothing.
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Full Coverage', 0)

    await user.click(screen.getByLabelText('forms:insuranceCoverages.collision'))
    await user.type(
      screen.getByLabelText('forms:insurance.deductible', {
        selector: '#vehicle-0-coverage-collision-deductible',
      }),
      '-1'
    )
    await user.click(screen.getByLabelText('forms:insuranceCoverages.collision'))
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync.mock.calls[0][0].vehicles[0].coverages).toEqual([])
  })

  it('sends a coverage carried with no amounts as a bare row', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Full Coverage', 0)

    await user.click(screen.getByLabelText('forms:insuranceCoverages.roadsideAssistance'))
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    const { vehicles } = createMutateAsync.mock.calls[0][0]
    expect(vehicles[0].coverages).toEqual([
      {
        coverage_key: 'roadside_assistance',
        limit_primary: null,
        limit_secondary: null,
        deductible: null,
        premium: null,
      },
    ])
  })

  it("starts with the vehicle attached when opened from that vehicle's tab", () => {
    render(<PolicyForm mode="create" initialVin={MIRAGE} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(screen.getByText('Mirage (2017 Mitsubishi Mirage)')).toBeInTheDocument()
    // Already attached, so it is no longer offered.
    const picker = screen.getByLabelText('insurance.addVehicle')
    expect(within(picker).queryByRole('option', { name: /Mirage/ })).not.toBeInTheDocument()
  })

  it('a suggested label is one tap, and is not offered twice', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'forms:insuranceFieldLabels.agentPhone' }))

    expect(screen.getByDisplayValue('forms:insuranceFieldLabels.agentPhone')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'forms:insuranceFieldLabels.agentPhone' })
    ).not.toBeInTheDocument()
  })

  it('"use this data" from a parsed document fills the policy AND attaches its matched vehicles', async () => {
    const user = userEvent.setup()
    cannedParse = {
      success: true,
      data: {
        provider: 'Progressive', policy_number: 'P-PDF', policy_type: 'Full Coverage',
        start_date: '2026-01-01', end_date: '2026-07-01', premium_amount: '600.00',
        premium_frequency: 'Semi-Annual', deductible: null,  no_claims_class: null,  notes: null,
      },
      vehicles: [
        { vin: RAM, matched: true, vehicle_name: 'Ram', premium_share: '320.00', deductible: '500.00', coverages: [{ coverage_key: 'collision', deductible: '500.00' }] },
        { vin: 'NOTINGARAGE000003', matched: false, vehicle_name: null, premium_share: '99.00', deductible: null, coverages: [] },
      ],
      confidence: {}, confidence_score: 90, parser_used: 'progressive', warnings: [],
    }
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'insuranceForm.importFromPdf' }))
    await user.click(screen.getByRole('button', { name: 'fake-use-parse' }))
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    const payload = createMutateAsync.mock.calls[0][0]
    expect(payload.policy_number).toBe('P-PDF')
    expect(payload.vehicles).toEqual([
      { vin: RAM, policy_type: 'Full Coverage', premium_share: 320, deductible: 500, no_claims_class: null, notes: null,
        coverages: [{ coverage_key: 'collision', limit_primary: null, limit_secondary: null, deductible: '500', premium: null }], fields: [] },
    ])
  })
})

describe('PolicyForm — allocation feedback', () => {
  it('shows the even split an empty share will resolve to, and warns when shares exceed the premium', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user, '600')
    await addVehicle(user, RAM, 'Full Coverage', 0)
    await addVehicle(user, MIRAGE, 'Liability', 1)

    // Nothing explicit: both vehicles take the even split.
    for (const input of screen.getAllByLabelText('insurance.vehicleShare')) {
      expect(input).toHaveAttribute('placeholder', 'insurance.evenSplit')
    }
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    await user.type(screen.getAllByLabelText('insurance.vehicleShare')[0], '700')
    expect(await screen.findByRole('alert')).toHaveTextContent('insurance.overAllocated')
  })

  it('warns when every share is fixed but they do not add up to the premium', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="edit" policy={existing()} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument() // 400 + 200 = 600

    const premium = screen.getByLabelText('insurance.policyPremium')
    await user.clear(premium)
    await user.type(premium, '700')
    expect(await screen.findByRole('alert')).toHaveTextContent('insurance.underAllocated')
  })

  it('★ unreadable text in the premium shows no split instead of crashing the form (#332)', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="edit" policy={existing()} onClose={vi.fn()} onSuccess={vi.fn()} />)

    const premium = screen.getByLabelText('insurance.policyPremium')
    await user.clear(premium)
    await user.type(premium, 'abc')
    // Still there, and with no premium there's nothing to hold the shares against.
    expect(screen.getByLabelText('insurance.policyPremium')).toHaveValue('abc')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('PolicyForm — edit and replace', () => {
  it('lets a named field be moved to where it belongs and saves that order', async () => {
    const user = userEvent.setup()
    const twoFields = existing({
      fields: [
        { label: 'Agent Phone', value: '555-0100' },
        { label: 'Claims Phone', value: '555-0199' },
      ],
    })
    render(<PolicyForm mode="edit" policy={twoFields} onClose={vi.fn()} onSuccess={vi.fn()} />)

    // The first field cannot go up and the last cannot go down: there is
    // nowhere for them to go, and a no-op button reads as a broken one.
    const up = screen.getAllByRole('button', { name: 'insurance.moveFieldUp' })
    expect(up[0]).toBeDisabled()
    await user.click(up[1])
    await user.click(screen.getByRole('button', { name: 'common:update' }))

    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    expect(updateMutateAsync.mock.calls[0][0].fields).toEqual([
      { label: 'Claims Phone', value: '555-0199' },
      { label: 'Agent Phone', value: '555-0100' },
    ])
  })


  it('edit sends the premium and the COMPLETE vehicle list together, keeping text it does not show', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="edit" policy={existing()} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'common:update' }))

    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    const payload = updateMutateAsync.mock.calls[0][0]
    expect(payload.id).toBe(7)
    expect(payload.premium_amount).toBe(600)
    expect(payload.fields).toEqual([{ label: 'Agent Phone', value: '555-0100' }])
    expect(payload.vehicles).toEqual([
      {
        vin: RAM, policy_type: 'Full Coverage', premium_share: 400, deductible: 500,
        no_claims_class: null,
        notes: null, effective_to: null,
        coverages: [
          {
            coverage_key: 'collision',
            limit_primary: null,
            limit_secondary: null,
            deductible: '500',
            premium: null,
          },
        ],
        fields: [{ label: 'Lienholder', value: 'Ally' }],
      },
      {
        vin: MIRAGE, policy_type: 'Liability', premium_share: 200, deductible: null,
        no_claims_class: null,
        notes: null, effective_to: null, coverages: [], fields: [],
      },
    ])
  })

  it('never sends a vehicle list for a policy covering vehicles the user cannot see (it would remove them)', async () => {
    const user = userEvent.setup()
    render(
      <PolicyForm mode="edit" policy={existing({ other_vehicle_count: 1 })} onClose={vi.fn()} onSuccess={vi.fn()} />
    )
    expect(screen.getByText('insurance.vehiclesLocked')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'common:update' }))

    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    expect(updateMutateAsync.mock.calls[0][0]).not.toHaveProperty('vehicles')
  })

  it('switching insurers starts blank, carries the vehicles, and posts to replace', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="replace" policy={existing()} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(screen.getByLabelText('insurance.provider *')).toHaveValue('')
    // The new term starts where the old one ends.
    expect(screen.getByLabelText('common:startDate *')).toHaveValue('2026-07-01')

    await user.type(screen.getByLabelText('insurance.provider *'), 'GEICO')
    await user.type(screen.getByLabelText('insurance.policyNumber *'), 'G-7')
    await user.type(screen.getByLabelText('common:endDate *'), '2027-01-01')
    await user.type(screen.getByLabelText('insurance.endOldOn'), '2026-06-15')
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(replaceMutateAsync).toHaveBeenCalledTimes(1))
    expect(replaceMutateAsync).toHaveBeenCalledWith({
      id: 7,
      provider: 'GEICO',
      policy_number: 'G-7',
      // Follows "end the old policy on": a switch may not overlap the old term.
      start_date: '2026-06-15',
      end_date: '2027-01-01',
      premium_amount: null,
      premium_frequency: 'Semi-Annual',
      notes: null,
      // The vehicles go with their coverage TYPE prefilled and everything else
      // blank: a new insurer's deductibles and limits are not the old one's.
      vehicles: [
        { vin: RAM, policy_type: 'Full Coverage', premium_share: null, deductible: null, no_claims_class: null, notes: null, coverages: [], fields: [] },
        { vin: MIRAGE, policy_type: 'Liability', premium_share: null, deductible: null, no_claims_class: null, notes: null, coverages: [], fields: [] },
      ],
      end_old_on: '2026-06-15',
    })
    expect(createMutateAsync).not.toHaveBeenCalled()
  })
})

describe('PolicyForm — code-review regressions', () => {
  it('switching insurers on a policy with HIDDEN vehicles sends no vehicle list, so none is left behind (CF-R1-H1)', async () => {
    const user = userEvent.setup()
    render(
      <PolicyForm mode="replace" policy={existing({ other_vehicle_count: 1 })} onClose={vi.fn()} onSuccess={vi.fn()} />
    )
    expect(screen.getByText('insurance.vehiclesLocked')).toBeInTheDocument()
    await user.type(screen.getByLabelText('insurance.provider *'), 'GEICO')
    await user.type(screen.getByLabelText('insurance.policyNumber *'), 'G-7')
    await user.type(screen.getByLabelText('common:endDate *'), '2027-01-01')
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(replaceMutateAsync).toHaveBeenCalledTimes(1))
    const payload = replaceMutateAsync.mock.calls[0][0]
    expect(payload).not.toHaveProperty('vehicles')
    expect(payload).not.toHaveProperty('vins')
  })

  it('switching insurers with a vehicle the user can only READ carries everything over instead of failing (CF-R2-M1)', async () => {
    const user = userEvent.setup()
    const policy = existing()
    policy.vehicles![1] = { ...policy.vehicles![1], can_edit: false }
    render(<PolicyForm mode="replace" policy={policy} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(screen.getByText('insurance.vehiclesLocked')).toBeInTheDocument()
    await user.type(screen.getByLabelText('insurance.provider *'), 'GEICO')
    await user.type(screen.getByLabelText('insurance.policyNumber *'), 'G-7')
    await user.type(screen.getByLabelText('common:endDate *'), '2027-01-01')
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(replaceMutateAsync).toHaveBeenCalledTimes(1))
    // Creating a link needs write access to the vehicle; carrying one does not.
    expect(replaceMutateAsync.mock.calls[0][0]).not.toHaveProperty('vehicles')
  })

  it('a mid-term switch starts the new policy the day the old one ends, and says where removed vehicles go (PR #177 review)', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="replace" policy={existing()} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(screen.queryByText('insurance.partialSwitch')).not.toBeInTheDocument()

    await user.type(screen.getByLabelText('insurance.endOldOn'), '2026-06-15')
    // The backend refuses a new policy that overlaps the old one.
    expect(screen.getByLabelText('common:startDate *')).toHaveValue('2026-06-15')

    await user.click(screen.getAllByRole('button', { name: 'insurance.removeVehicle' })[1])
    expect(screen.getByText('insurance.partialSwitch')).toBeInTheDocument()
  })

  it("switching insurers saves the NEW insurer's coverage edits instead of discarding them (CF-R1-H2)", async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="replace" policy={existing()} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.type(screen.getByLabelText('insurance.provider *'), 'GEICO')
    await user.type(screen.getByLabelText('insurance.policyNumber *'), 'G-7')
    await user.type(screen.getByLabelText('common:endDate *'), '2027-01-01')
    await user.selectOptions(screen.getAllByLabelText('insurance.policyType *')[1], 'Full Coverage')
    await user.type(screen.getAllByLabelText('insurance.deductible')[0], '1000')
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(replaceMutateAsync).toHaveBeenCalledTimes(1))
    const { vehicles } = replaceMutateAsync.mock.calls[0][0]
    expect(vehicles[0]).toMatchObject({ vin: RAM, deductible: 1000 })
    expect(vehicles[1]).toMatchObject({ vin: MIRAGE, policy_type: 'Full Coverage' })
  })

  it('a premium change with the vehicle list locked says what happens to the shares (CF-R1-M2)', async () => {
    const user = userEvent.setup()
    render(
      <PolicyForm mode="edit" policy={existing({ other_vehicle_count: 1 })} onClose={vi.fn()} onSuccess={vi.fn()} />
    )
    const premium = screen.getByLabelText('insurance.policyPremium')
    await user.clear(premium)
    await user.type(premium, '700')
    await user.click(screen.getByRole('button', { name: 'common:update' }))

    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    const payload = updateMutateAsync.mock.calls[0][0]
    expect(payload.share_strategy).toBe('rescale')
    expect(payload).not.toHaveProperty('vehicles')
  })

  it('a vehicle the user can see but not write is shown read-only, with no remove control (CF-R1-M1)', () => {
    const policy = existing()
    policy.vehicles![1] = { ...policy.vehicles![1], can_edit: false }
    render(<PolicyForm mode="edit" policy={policy} onClose={vi.fn()} onSuccess={vi.fn()} />)

    expect(screen.getByText('insurance.vehicleReadOnly')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'insurance.removeVehicle' })).toHaveLength(1)
    expect(screen.getAllByLabelText('insurance.deductible')[0]).toBeEnabled()
    expect(screen.getAllByLabelText('insurance.deductible')[1]).toBeDisabled()
  })

  it('a parsed document fills in the vehicle whose tab opened the form instead of skipping it (CF-R1-M3)', async () => {
    const user = userEvent.setup()
    cannedParse = {
      success: true,
      data: {
        provider: 'Progressive', policy_number: 'P-PDF', policy_type: 'Liability',
        start_date: '2026-01-01', end_date: '2026-07-01', premium_amount: '280.00',
        premium_frequency: 'Semi-Annual', deductible: null,  no_claims_class: null,  notes: null,
      },
      vehicles: [{ vin: MIRAGE, matched: true, vehicle_name: 'Mirage', premium_share: '280.00', deductible: '250.00', coverages: [] }],
      confidence: {}, confidence_score: 90, parser_used: 'progressive', warnings: [],
    }
    render(<PolicyForm mode="create" initialVin={MIRAGE} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'insuranceForm.importFromPdf' }))
    await user.click(screen.getByRole('button', { name: 'fake-use-parse' }))
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync.mock.calls[0][0].vehicles).toEqual([
      { vin: MIRAGE, policy_type: 'Liability', premium_share: 280, deductible: 250, no_claims_class: null, notes: null, coverages: [], fields: [] },
    ])
  })

  it('an incomplete named field says why Save did nothing (CF-R1-M4)', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await user.click(screen.getByRole('button', { name: 'forms:insuranceFieldLabels.agentPhone' }))
    // A label with no value.
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    expect(await screen.findByText('insurance.fieldIncomplete')).toBeInTheDocument()
    expect(createMutateAsync).not.toHaveBeenCalled()
  })

  it('the split placeholder rounds DOWN like the backend and says "about" when cents are left over (CF-R1-F1)', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user, '100')
    await addVehicle(user, RAM, 'Full Coverage', 0)
    await addVehicle(user, MIRAGE, 'Liability', 1)
    // 100 / 2 is exact.
    expect(screen.getAllByLabelText('insurance.vehicleShare')[0]).toHaveAttribute('placeholder', 'insurance.evenSplit')

    const premium = screen.getByLabelText('insurance.policyPremium')
    await user.clear(premium)
    await user.type(premium, '100.01')
    await waitFor(() =>
      expect(screen.getAllByLabelText('insurance.vehicleShare')[0]).toHaveAttribute('placeholder', 'insurance.evenSplitAbout')
    )
  })
})

describe('PolicyForm: a rejected submit (G1b-69)', () => {
  const premiumRejected = validationError({ premium_amount: 'Input should be a valid decimal' })
  // The policy form's failures toast; a stand-in element lets the shared guard read it.
  const banner = (): HTMLElement | null => (vi.mocked(toast.error).mock.calls.length > 0 ? document.body : null)

  it('toasts on a non-422 failure instead of staying silent', async () => {
    createMutateAsync.mockRejectedValueOnce(new Error('Network Error'))
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Full Coverage', 0)
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(toast.error).toHaveBeenCalledWith('Failed to insurance.saveAction. Network Error')
    expect(document.getElementById('premium_amount-error')).toBeNull()
  })

  it('shows a bad premium under its own field and does not toast', async () => {
    createMutateAsync.mockRejectedValueOnce(premiumRejected)
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Full Coverage', 0)
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(document.getElementById('premium_amount-error')).not.toBeNull())
    expect(document.getElementById('premium_amount-error')).toHaveTextContent('Input should be a valid decimal')
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('a coverage rule no field shows toasts in its own words', async () => {
    // CoverageEntry's model rule answers at the coverage's own loc, which has no field.
    createMutateAsync.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: {
        status: 422,
        data: {
          error: true,
          message: 'Validation error',
          details: [{
            type: 'value_error',
            loc: ['body', 'vehicles', '0', 'coverages', '1'],
            msg: "Value error, A coverage was given an amount it doesn't have",
          }],
        },
      },
    })
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Full Coverage', 0)
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(toast.error).toHaveBeenCalledWith("A coverage was given an amount it doesn't have")
  })

  it('saves a comma-decimal premium as a number', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user, '1234,50')
    await addVehicle(user, RAM, 'Full Coverage', 0)
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync.mock.calls[0][0]).toMatchObject({ premium_amount: 1234.5 })
  })

  // Named controls that aren't payload fields go here. None today.
  const UI_ONLY: string[] = []
  // Coverage checkboxes have no inline error, so they stay out of knownFields
  // and a 422 on one toasts.
  const BANNER_ROUTED = /^vehicles\.\d+\.coverages\.\d+\.included$/

  // Guard for knownFields drift and silent fields: a 422 on any field the form
  // registers has to show up under that field, or toast for a checkbox.
  // Mutants: drop a name from knownFields (it toasts), or drop a field's error
  // (it goes silent).
  it('guard: a 422 on each field shows under it, or toasts for a coverage checkbox', async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Full Coverage', 0)
    const form = document.getElementById('insurance-form') as HTMLFormElement
    const names = registeredFieldNames(form, UI_ONLY)
    // An empty sweep would pass, so pin a few names it must contain.
    expect(names).toEqual(expect.arrayContaining(['provider', 'premium_amount', 'premium_frequency']))

    // A vehicle row's own inputs have to be in the sweep too, or it proves nothing about them.
    expect(names).toEqual(
      expect.arrayContaining(['notes', 'vehicles.0.policy_type', 'vehicles.0.premium_share', 'vehicles.0.deductible'])
    )

    const wrong: string[] = []
    for (const name of names) {
      vi.mocked(toast.error).mockClear()
      const want = BANNER_ROUTED.test(name) ? 'banner' : 'field'
      const got = await whereA422Lands(form, createMutateAsync, name, `bad ${name}`, banner)
      if (got !== want) wrong.push(`${name}: ${got}`)
    }
    expect(wrong).toEqual([])
  })
})

describe('PolicyForm — Europe (#211)', () => {
  beforeEach(() => {
    profileState.country = 'FR'
    profileState.policyTypes = ['Third Party', 'Third Party Extended', 'Full Coverage', 'Other']
    profileState.coverageKeys = ['third_party_liability', 'glass', 'theft']
    profileState.noClaims = { scheme: 'crm', name: 'Bonus-malus (CRM)', pattern: '^[0-3][.,][0-9]{2}$', example: '0.50' }
  })
  afterEach(() => {
    profileState.country = null
    profileState.policyTypes = []
    profileState.coverageKeys = []
    profileState.noClaims = null
  })

  it("offers the profile's formulas first, names the bonus-malus field after its scheme and sends the class", async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await addVehicle(user, RAM, 'Third Party', 0)
    const select = screen.getAllByLabelText('insurance.policyType *')[0] as HTMLSelectElement
    const values = Array.from(select.options).map((option) => option.value).filter(Boolean)
    expect(values.slice(0, 4)).toEqual(['Third Party', 'Third Party Extended', 'Full Coverage', 'Other'])
    expect(values).toContain('Liability')
    const noClaims = screen.getByLabelText('Bonus-malus (CRM)') as HTMLInputElement
    expect(noClaims.placeholder).toBe('0.50')
    await user.type(noClaims, '0.50')
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync.mock.calls[0][0].vehicles[0]).toMatchObject({
      vin: RAM, policy_type: 'Third Party', no_claims_class: '0.50',
    })
  })

  it("shows the profile's coverages first and the rest behind « more coverages »", async () => {
    const user = userEvent.setup()
    render(<PolicyForm mode="create" initialVin={RAM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(screen.getByLabelText('forms:insuranceCoverages.thirdPartyLiability')).toBeInTheDocument()
    expect(screen.getByLabelText('forms:insuranceCoverages.theft')).toBeInTheDocument()
    expect(screen.queryByLabelText('forms:insuranceCoverages.collision')).not.toBeInTheDocument()
    const more = screen.getByRole('button', { name: 'insuranceCoverages.moreCoverages' })
    expect(more).toHaveAttribute('aria-expanded', 'false')
    await user.click(more)
    expect(screen.getByLabelText('forms:insuranceCoverages.collision')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'insuranceCoverages.lessCoverages' })).toBeInTheDocument()
  })

  it('a bad amount under « more coverages » opens the list again when the client check stops a save on it', async () => {
    // Folded away, the row's error landed on nothing and the save did nothing.
    const user = userEvent.setup()
    render(<PolicyForm mode="create" initialVin={RAM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await fillPolicy(user)
    await user.selectOptions(screen.getAllByLabelText('insurance.policyType *')[0], 'Full Coverage')
    await user.click(screen.getByRole('button', { name: 'insuranceCoverages.moreCoverages' }))
    await user.click(screen.getByLabelText('forms:insuranceCoverages.collision'))
    const deductible = '#vehicle-0-coverage-collision-deductible'
    await user.type(screen.getByLabelText('forms:insurance.deductible', { selector: deductible }), '-1')
    await user.click(screen.getByRole('button', { name: 'insuranceCoverages.lessCoverages' }))
    expect(document.querySelector(deductible)).toBeNull()
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(document.querySelector(deductible)).not.toBeNull())
    expect(document.querySelector(deductible)).toHaveAttribute('aria-invalid', 'true')
    expect(createMutateAsync).not.toHaveBeenCalled()
  })

  // Folds « more coverages » with a bad collision deductible in it, then saves, so the list
  // reopens on the error. Same setup as the test above.
  const reopenOnBadDeductible = async (user: ReturnType<typeof userEvent.setup>): Promise<string> => {
    await fillPolicy(user)
    await user.selectOptions(screen.getAllByLabelText('insurance.policyType *')[0], 'Full Coverage')
    await user.click(screen.getByRole('button', { name: 'insuranceCoverages.moreCoverages' }))
    await user.click(screen.getByLabelText('forms:insuranceCoverages.collision'))
    const deductible = '#vehicle-0-coverage-collision-deductible'
    await user.type(screen.getByLabelText('forms:insurance.deductible', { selector: deductible }), '-1')
    await user.click(screen.getByRole('button', { name: 'insuranceCoverages.lessCoverages' }))
    await user.click(screen.getByRole('button', { name: 'common:create' }))
    await waitFor(() => expect(document.querySelector(deductible)).toHaveAttribute('aria-invalid', 'true'))
    return deductible
  }

  it('clearing the bad amount under « more coverages » leaves its input on screen', async () => {
    // The list used to fold the moment the error cleared, taking the input out from under the cursor.
    const user = userEvent.setup()
    render(<PolicyForm mode="create" initialVin={RAM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const deductible = await reopenOnBadDeductible(user)

    await user.clear(document.querySelector(deductible) as HTMLInputElement)
    expect(document.querySelector(deductible)).not.toBeNull()
    expect(screen.getByRole('button', { name: 'insuranceCoverages.lessCoverages' })).toHaveAttribute('aria-expanded', 'true')
  })

  it('retyping the bad amount under « more coverages » saves what was typed', async () => {
    // The first valid keystroke folded the list, so "500" saved as 5.
    const user = userEvent.setup()
    render(<PolicyForm mode="create" initialVin={RAM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const deductible = await reopenOnBadDeductible(user)

    const input = document.querySelector(deductible) as HTMLInputElement
    await user.tripleClick(input)
    await user.keyboard('500')
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    const collision = createMutateAsync.mock.calls[0][0].vehicles[0].coverages.find(
      (c: { coverage_key: string }) => c.coverage_key === 'collision'
    )
    expect(collision).toMatchObject({ deductible: '500' })
  })

  it('« less coverages » does nothing while an error sits in the list, so fixing it later folds nothing', async () => {
    // The click used to look dead and then fold the list on the next valid keystroke.
    const user = userEvent.setup()
    render(<PolicyForm mode="create" initialVin={RAM} onClose={vi.fn()} onSuccess={vi.fn()} />)
    const deductible = await reopenOnBadDeductible(user)

    const less = screen.getByRole('button', { name: 'insuranceCoverages.lessCoverages' })
    expect(less).toBeDisabled()
    await user.click(less)
    expect(document.querySelector(deductible)).not.toBeNull()
    const input = document.querySelector(deductible) as HTMLInputElement
    await user.tripleClick(input)
    await user.keyboard('500')
    expect(document.querySelector(deductible)).not.toBeNull()
    expect(document.querySelector(deductible)).toHaveValue('500')
    expect(document.querySelector(deductible)).not.toHaveAttribute('aria-invalid', 'true')
  })

  it('a vehicle a French document named by its plate is attached with the document’s class and coverages', async () => {
    const user = userEvent.setup()
    cannedParse = {
      success: true,
      source: 'text',
      data: {
        provider: 'MAIF', policy_number: '1234567', policy_type: 'Third Party Extended',
        start_date: '2026-01-01', end_date: '2026-12-31', premium_amount: '612.40',
        premium_frequency: 'Annual', deductible: '300', no_claims_class: '0.50', notes: null,
      },
      vehicles: [
        { vin: RAM, plate: 'AB-123-CD', matched: true, matched_by: 'plate', vehicle_name: 'Ram', premium_share: null, deductible: '300', no_claims_class: '0.50', coverages: [{ coverage_key: 'glass', deductible: '80' }] },
        { vin: null, plate: 'EF-456-GH', matched: false, matched_by: 'plate', vehicle_name: null, premium_share: null, deductible: null, no_claims_class: null, coverages: [] },
      ],
      plates: ['AB-123-CD', 'EF-456-GH'],
      coverages: [{ coverage_key: 'glass', deductible: '80' }],
      confidence: {}, confidence_score: 85, parser_used: 'FrenchInsurance', warnings: [],
    }
    render(<PolicyForm mode="create" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'insuranceForm.importFromPdf' }))
    await user.click(screen.getByRole('button', { name: 'fake-use-parse' }))
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    const payload = createMutateAsync.mock.calls[0][0]
    expect(payload.provider).toBe('MAIF')
    expect(payload.vehicles).toHaveLength(1)
    expect(payload.vehicles[0]).toMatchObject({
      vin: RAM, policy_type: 'Third Party Extended', deductible: 300, no_claims_class: '0.50',
      coverages: [{ coverage_key: 'glass', deductible: '80', premium: null }],
    })
  })

  it('a document naming no vehicle the garage knows still fills the one vehicle whose tab opened the form', async () => {
    const user = userEvent.setup()
    cannedParse = {
      success: true,
      source: 'llm',
      data: {
        provider: 'MACIF', policy_number: 'M-77', policy_type: 'Third Party',
        start_date: '2026-01-01', end_date: '2026-12-31', premium_amount: '480',
        premium_frequency: 'Annual', deductible: null, no_claims_class: '0.64', notes: null,
      },
      vehicles: [
        { vin: null, plate: 'EF-456-GH', matched: false, matched_by: 'plate', vehicle_name: null, premium_share: null, deductible: null, no_claims_class: '0.64', coverages: [] },
      ],
      plates: ['EF-456-GH'],
      coverages: [{ coverage_key: 'theft', deductible: '300' }],
      confidence: {}, confidence_score: 70, parser_used: 'vision:llava', warnings: [],
    }
    render(<PolicyForm mode="create" initialVin={MIRAGE} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'insuranceForm.importFromPdf' }))
    await user.click(screen.getByRole('button', { name: 'fake-use-parse' }))
    await user.click(screen.getByRole('button', { name: 'common:create' }))

    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    const payload = createMutateAsync.mock.calls[0][0]
    expect(payload.vehicles).toHaveLength(1)
    expect(payload.vehicles[0]).toMatchObject({
      vin: MIRAGE, policy_type: 'Third Party', no_claims_class: '0.64',
      coverages: [{ coverage_key: 'theft', deductible: '300' }],
    })
  })

  it('edit shows the stored class even without a country, and keeps it on save', async () => {
    profileState.noClaims = null
    const user = userEvent.setup()
    const [first] = existing().vehicles ?? []
    if (!first) throw new Error('fixture has no vehicle')
    const policy = existing({ vehicles: [{ ...first, no_claims_class: 'SF 12' }] })
    render(<PolicyForm mode="edit" policy={policy} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect((screen.getByLabelText('insurance.noClaimsClass') as HTMLInputElement).value).toBe('SF 12')
    await user.click(screen.getByRole('button', { name: 'common:update' }))
    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    expect(updateMutateAsync.mock.calls[0][0].vehicles[0]).toMatchObject({ vin: RAM, no_claims_class: 'SF 12' })
  })
})

describe("PolicyForm: money the app writes shows the currency's decimals", () => {
  const box = (id: string): HTMLInputElement => document.getElementById(id) as HTMLInputElement
  const shown = (): string[] => [
    (screen.getByLabelText('insurance.policyPremium') as HTMLInputElement).value,
    box('vehicle-0-share').value,
    box('vehicle-1-share').value,
    (screen.getAllByLabelText('insurance.deductible')[0] as HTMLInputElement).value,
    box('vehicle-0-coverage-collision-deductible').value,
  ]

  const untouchedUpdate = async (): Promise<Record<string, unknown>> => {
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: 'common:update' }))
    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    return updateMutateAsync.mock.calls[0][0]
  }

  // The coverage deductible goes out as the string the payload has always sent.
  const storedNumbers = {
    premium_amount: 600,
    vehicles: [
      { premium_share: 400, deductible: 500, coverages: [{ coverage_key: 'collision', deductible: '500' }] },
      { premium_share: 200, deductible: null },
    ],
  }

  it('an edit shows the premium, shares, deductible and coverage deductible with their cents, and the untouched Update sends the stored numbers', async () => {
    render(<PolicyForm mode="edit" policy={existing()} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(shown()).toEqual(['600.00', '400.00', '200.00', '500.00', '500.00'])
    expect(await untouchedUpdate()).toMatchObject(storedNumbers)
  })

  it('yen: the same policy shows every amount with no cents, and the untouched Update sends the same numbers', async () => {
    // Guard: main shows these too, but a box stuck at 2 places doesn't.
    currency.code = 'JPY'
    render(<PolicyForm mode="edit" policy={existing()} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(shown()).toEqual(['600', '400', '200', '500', '500'])
    expect(await untouchedUpdate()).toMatchObject(storedNumbers)
  })

  it("a count slot stays plain: rental reimbursement's maximum days show 30 beside a daily limit of 40.00", async () => {
    // The days half is a guard: a count is days, not money, so it never pads. The daily limit beside it does.
    const [first, second] = existing().vehicles ?? []
    if (!first || !second) throw new Error('fixture has two vehicles')
    const rental = { coverage_key: 'rental_reimbursement' as const, limit_primary: '40.00', limit_secondary: '30' }
    const policy = existing({ vehicles: [{ ...first, coverages: [rental] }, second] })
    render(<PolicyForm mode="edit" policy={policy} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(box('vehicle-0-coverage-rental_reimbursement-limit_primary').value).toBe('40.00')
    expect(box('vehicle-0-coverage-rental_reimbursement-limit_secondary').value).toBe('30')

    const payload = await untouchedUpdate()
    expect((payload.vehicles as Array<{ coverages: unknown }>)[0].coverages).toEqual([
      { coverage_key: 'rental_reimbursement', limit_primary: '40', limit_secondary: '30', deductible: null, premium: null },
    ])
  })
})
