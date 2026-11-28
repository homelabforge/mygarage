// ============================================================================
// Section A: Generated type aliases from OpenAPI schema
// Source of truth: backend Pydantic models -> openapi.json -> api.generated.ts
// Run `bun run generate:api` after backend schema changes and commit both files.
// ============================================================================

import type { components } from './api.generated'

export type HoursRecord = components['schemas']['HoursRecordResponse']
export type HoursRecordCreate = components['schemas']['HoursRecordCreate']
export type HoursRecordUpdate = components['schemas']['HoursRecordUpdate']
export type HoursRecordListResponse = components['schemas']['HoursRecordListResponse']
export type NearestHours = components['schemas']['NearestHoursResponse']

// Sources are a subset of OdometerSource in types/odometer.ts, which
// utils/readingSource.ts labels for both lists.
