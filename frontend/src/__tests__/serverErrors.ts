/**
 * Helpers for the rejected-submit tests.
 *
 * `validationError` builds the axios-shaped 422 MyGarage sends, one problem per
 * field, so a test can aim a server error at a named control.
 * `registeredFieldNames` reads the names react-hook-form put on a rendered
 * form, which is what the knownFields guards compare against.
 * `submitAndSettle` and `whereA422Lands` let a guard wait for the save to
 * finish instead of guessing with a timer.
 * `dropQueuedOnces` keeps a rejection a failed test never used out of the next test.
 */
import { fireEvent, waitFor, within } from '@testing-library/react'
import { expect, type Mock } from 'vitest'
import type { components } from '@/types/api.generated'

/**
 * An axios-shaped 422 whose body names each field once, under `body`. The
 * type is a plain field check, not a validator's own rule: a rule nothing
 * places is said in the banner in its own words, which would read as placed.
 */
export function validationError(problems: Record<string, string>): {
  isAxiosError: true
  message: string
  response: { status: 422; data: components['schemas']['ValidationProblem'] }
} {
  return {
    isAxiosError: true,
    message: 'Request failed with status code 422',
    response: {
      status: 422,
      data: {
        error: true,
        message: 'Validation error',
        details: Object.entries(problems).map(([field, msg]) => ({
          type: 'string_too_long',
          loc: ['body', field],
          msg,
        })),
      },
    },
  }
}

/**
 * Every `name` the form's controls carry, once each, minus the UI-only ones the
 * caller lists. register() writes the field path as `name`, so this is the set
 * a server error can be addressed to.
 */
export function registeredFieldNames(form: HTMLFormElement, uiOnly: readonly string[] = []): string[] {
  const names = Array.from(form.querySelectorAll<HTMLElement>('[name]'), (el) => el.getAttribute('name') ?? '')
  return [...new Set(names)].filter((name) => name !== '' && !uiOnly.includes(name)).sort()
}

/** The button that submits `form`: inside it, or in a footer pointing at it with `form=`. */
function submitButtonOf(form: HTMLFormElement): HTMLButtonElement {
  const button =
    form.querySelector<HTMLButtonElement>('button[type="submit"]') ??
    (form.id ? document.querySelector<HTMLButtonElement>(`button[type="submit"][form="${form.id}"]`) : null)
  if (!button) throw new Error(`no submit button for form #${form.id}`)
  return button
}

/**
 * Submit `form` and wait for the save to finish. The submit button is disabled
 * while react-hook-form is submitting and comes back once the catch has run, so
 * whatever the failure shows is on screen by then.
 */
export async function submitAndSettle(form: HTMLFormElement): Promise<void> {
  const button = submitButtonOf(form)
  fireEvent.submit(form)
  // If it never went disabled, waiting for it to be enabled proves nothing.
  expect(button).toBeDisabled()
  await waitFor(() => expect(button).toBeEnabled())
}

/** Where a field's server error ended up: with its field, only in the banner, or nowhere. */
export type Landing = 'field' | 'banner' | 'silent'

/**
 * Reject the next save with a 422 naming only `name`, submit, and say where
 * `msg` went. A 422 banner never repeats a field's message, so finding `msg` in
 * the form means it sits with its field. Keep `msg` unique per call, so an
 * older error can't answer for this one.
 */
export async function whereA422Lands(
  form: HTMLFormElement,
  save: Mock,
  name: string,
  msg: string,
  banner: () => HTMLElement | null
): Promise<Landing> {
  const calls = save.mock.calls.length
  save.mockRejectedValueOnce(validationError({ [name]: msg }))
  await submitAndSettle(form)
  // Client validation blocking the submit would read as silent otherwise.
  expect(save, `${name}: the save never ran`).toHaveBeenCalledTimes(calls + 1)
  if (within(form).queryByText(msg)) return 'field'
  return banner() ? 'banner' : 'silent'
}

/**
 * An afterEach hook that drops any one-off result a test queued and never used,
 * keeping each mock's default. `vi.clearAllMocks()` keeps a queued
 * `mockRejectedValueOnce`, so a test that failed before its submit would hand
 * its 422 to the next test's save. Call it at module level, where nothing is
 * queued yet: `getMockImplementation()` hands back a queued one-off instead of
 * the default, so the defaults are read now, not in the hook.
 */
export function dropQueuedOnces(...mocks: Mock[]): () => void {
  const defaults = mocks.map((mock) => mock.getMockImplementation())
  return () => {
    mocks.forEach((mock, i) => {
      mock.mockReset()
      const fallback = defaults[i]
      if (fallback) mock.mockImplementation(fallback)
    })
  }
}

/** An axios-shaped 422 with an upper bound on one field, `ctx` and all, the way the server sends it. */
export function boundError(field: string, le: number): ReturnType<typeof validationError> {
  const error = validationError({})
  error.response.data.details = [
    { type: 'less_than_equal', loc: ['body', field], msg: `Input should be less than or equal to ${le}`, ctx: { le } },
  ]
  return error
}

/**
 * Reject the next save with an upper bound of `le` on `name`, submit, and say
 * whether the form shows `expected`: the bound in the unit the field reads in.
 */
export async function boundReads(
  form: HTMLFormElement,
  save: Mock,
  name: string,
  le: number,
  expected: string
): Promise<boolean> {
  const calls = save.mock.calls.length
  save.mockRejectedValueOnce(boundError(name, le))
  await submitAndSettle(form)
  expect(save, `${name}: the save never ran`).toHaveBeenCalledTimes(calls + 1)
  return within(form).queryByText(expected) !== null
}
