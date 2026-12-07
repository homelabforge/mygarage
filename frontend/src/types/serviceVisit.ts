// ============================================================================
// Section A: Generated type aliases from OpenAPI schema
// Source of truth: backend Pydantic models -> openapi.json -> api.generated.ts
// Run `bun run generate:api` after backend schema changes and commit both files.
// ============================================================================

import type { components } from './api.generated'

export type ServiceLineItem = components['schemas']['ServiceLineItemResponse']
export type ServiceLineItemCreate = components['schemas']['ServiceLineItemCreate']
export type ServiceLineItemUpdate = components['schemas']['ServiceLineItemUpdate']
export type ServiceVisit = components['schemas']['ServiceVisitResponse']
export type ServiceVisitCreate = components['schemas']['ServiceVisitCreate']
export type ServiceVisitUpdate = components['schemas']['ServiceVisitUpdate']
export type ServiceVisitListResponse = components['schemas']['ServiceVisitListResponse']
export type ServiceDescriptionsResponse = components['schemas']['ServiceDescriptionsResponse']

// Derive union types from generated schema fields
export type ServiceCategory = NonNullable<ServiceLineItem['category']>
export type InspectionResult = NonNullable<ServiceLineItem['inspection_result']>
export type InspectionSeverity = NonNullable<ServiceLineItem['inspection_severity']>

// ============================================================================
// Section B: Hand-maintained frontend-only types
// These types exist only in the frontend for form/UI state management.
// ============================================================================

import type { ReminderDraft } from './reminder'

// A supply consumed by a line item, quantity in the CALLER's units — display
// units in form state (SupplyUsedPicker, ServiceVisitFormLineItem), canonical
// units on the wire (ServiceLineItemCreate/Update.supplies_used). Shared name
// so both ends of the display<->canonical conversion agree on shape.
export interface SupplyUsedEntry {
  supply_id: number
  quantity: number
}

// Form data types for creating visits with inline line items
export interface ServiceVisitFormLineItem {
  id?: number
  tempId?: number
  description: string
  category: ServiceCategory | ''
  /** Canonical maintenance type code; blank lets the backend classify. */
  maintenance_type?: string | null
  cost: number | undefined
  notes: string
  is_inspection: boolean
  inspection_result: InspectionResult | ''
  inspection_severity: InspectionSeverity | ''
  triggered_by_inspection_id: number | undefined
  // Seeded from the stored item and sent back as is, so an edit never clears them.
  is_recall: boolean
  recall_id: number | null
  is_warranty: boolean
  warranty_id: number | null
  reminderDraft?: ReminderDraft
  supplies_used?: SupplyUsedEntry[]
}

export interface ServiceVisitFormData {
  vendor_id: number | undefined
  date: string
  odometer_km: number | undefined
  // Task 14 — dimensionless engine-hours reading (hour-metered vehicles). No
  // unit conversion, unlike odometer_km (mirrors FuelRecordForm's engine_hours).
  engine_hours: number | undefined
  notes: string
  insurance_claim_number: string
  invoice_number: string
  po_number: string
  work_order_number: string
  tax_amount: number | undefined
  shop_supplies: number | undefined
  misc_fees: number | undefined
  line_items: ServiceVisitFormLineItem[]
}
