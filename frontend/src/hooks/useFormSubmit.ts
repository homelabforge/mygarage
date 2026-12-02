import { useState, useCallback } from 'react'
import type { FieldValues, Path, UseFormSetError } from 'react-hook-form'
import { actionErrorMessage, getActionErrorMessage } from '@/utils/httpErrorHandler'
import { applyServerErrors, type FieldUnits } from '@/utils/apiFormErrors'

interface UseFormSubmitOptions<T extends FieldValues> {
  onSuccess: () => void
  onClose: () => void
  /**
   * Action description fed into the translated "Failed to {{action}}. …"
   * template — the caller passes the translated string of a `*.saveAction`
   * key (e.g. warranty.saveAction), not the key itself. Required so every consumer
   * surfaces a real backend `detail` on 400/401/403/404/422 (via
   * getActionErrorMessage) instead of the raw axios `err.message` status
   * line this hook used to fall back to — the same #140 opaque-string class
   * the rest of this release fixes everywhere else.
   */
  action: string
  /**
   * The form's react-hook-form `setError` and the fields it renders. With
   * these, a 422's problems land under their fields; one the form can't show
   * (or a failure with no field at all) still goes to the banner. `units`
   * names the fields shown in converted units, so a bound reads in them.
   */
  fields?: {
    setError: UseFormSetError<T>
    known: ReadonlyArray<Path<T>>
    units?: FieldUnits<Path<T>>
  }
}

/**
 * Hook that extracts the common form submit pattern:
 * - Manages error state
 * - Wraps submit function with try/catch
 * - Calls onSuccess + onClose on success
 * - Extracts error message on failure
 *
 * Note: isSubmitting is intentionally NOT managed here because
 * all forms use react-hook-form's formState.isSubmitting instead.
 */
export function useFormSubmit<T extends FieldValues>(
  submitFn: (data: T) => Promise<void>,
  { onSuccess, onClose, action, fields }: UseFormSubmitOptions<T>,
): {
  error: string | null
  setError: React.Dispatch<React.SetStateAction<string | null>>
  handleSubmit: (data: T) => Promise<void>
} {
  const [error, setError] = useState<string | null>(null)

  const handleSubmit = useCallback(
    async (data: T) => {
      setError(null)
      try {
        await submitFn(data)
        onSuccess()
        onClose()
      } catch (err) {
        if (!fields) {
          setError(getActionErrorMessage(err, action))
          return
        }
        const { parsed, attached, unhandled } = applyServerErrors(fields.setError, err, fields.known, fields.units)
        // Every problem sits under its field, so no banner. Anything left over still needs one.
        setError(attached.length > 0 && unhandled.length === 0 ? null : actionErrorMessage(parsed, action))
      }
    },
    [submitFn, onSuccess, onClose, action, fields],
  )

  return { error, setError, handleSubmit }
}
