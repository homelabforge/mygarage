/**
 * Files held for a record that isn't saved yet: picked here, or read by the
 * receipt or invoice reader. Each ticked one goes up once the record saves.
 */
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Paperclip, X } from 'lucide-react'
import { Button, Checkbox, IconButton, Mono } from './ui'
import {
  ATTACHMENT_ACCEPT,
  attachmentProblem,
  attachmentSize,
  normalizedAttachment,
  type PendingFile,
} from '../utils/attachmentFile'
import { uploadMaxBytes, uploadMaxMb } from '../utils/uploadLimits'
import { usePublicSettings } from '@/hooks/queries/usePublicSettings'

export type { PendingFile } from '../utils/attachmentFile'

interface PendingAttachmentsProps {
  files: PendingFile[]
  onChange: (next: PendingFile[]) => void
  disabled?: boolean
  /** Off where the record already has its own upload (an edit). */
  showPicker?: boolean
  /** The tick's label, from the form ("Attach {{name}} to this visit when saving"). */
  attachLabel: (name: string) => string
  /** The note for a read file the upload won't take, from the form. */
  notAttachableLabel: (name: string) => string
}

/** A file the picker refused, and why. */
interface Refusal {
  name: string
  reason: string
}

export default function PendingAttachments({
  files,
  onChange,
  disabled,
  showPicker = true,
  attachLabel,
  notAttachableLabel,
}: PendingAttachmentsProps): React.JSX.Element | null {
  const { t } = useTranslation('forms')
  const publicSettings = usePublicSettings()
  const maxMb = uploadMaxMb(publicSettings)
  const inputRef = useRef<HTMLInputElement>(null)
  const [refusals, setRefusals] = useState<Refusal[]>([])

  const pick = (picked: FileList | null): void => {
    const added: PendingFile[] = []
    const refused: Refusal[] = []
    for (const file of Array.from(picked ?? [])) {
      const reason = attachmentProblem(file, t, uploadMaxBytes(publicSettings))
      if (reason) refused.push({ name: file.name, reason })
      else added.push({ file: normalizedAttachment(file), attachable: true, attach: true })
    }
    setRefusals(refused)
    if (added.length > 0) onChange([...files, ...added])
    // Cleared so the same file can be picked again after a remove.
    if (inputRef.current) inputRef.current.value = ''
  }

  if (!showPicker && files.length === 0) return null

  return (
    <div className="space-y-2">
      {files.length > 0 && (
        <ul className="space-y-2">
          {files.map((entry, index) => (
            <li key={index} className="flex items-center gap-3 text-sm">
              <div className="min-w-0 flex-1">
                {entry.attachable ? (
                  <Checkbox
                    id={`attach-file-${index}`}
                    label={attachLabel(entry.file.name)}
                    checked={entry.attach}
                    onChange={(e) => {
                      const attach = e.target.checked
                      onChange(files.map((f, i) => (i === index ? { ...f, attach } : f)))
                    }}
                    disabled={disabled}
                  />
                ) : (
                  <p className="text-text-mute" data-testid="file-not-attachable">
                    {notAttachableLabel(entry.file.name)}
                  </p>
                )}
              </div>
              <Mono size="xs" tone="muted">
                {attachmentSize(entry.file.size, t)}
              </Mono>
              <IconButton
                icon={X}
                label={t('pendingAttachments.remove', { name: entry.file.name })}
                variant="ghost"
                size="sm"
                disabled={disabled}
                onClick={() => onChange(files.filter((_, i) => i !== index))}
              />
            </li>
          ))}
        </ul>
      )}

      {showPicker && (
        <div className="space-y-1">
          <input
            ref={inputRef}
            type="file"
            accept={ATTACHMENT_ACCEPT}
            multiple
            className="hidden"
            aria-label={t('pendingAttachments.add')}
            onChange={(e) => pick(e.target.files)}
          />
          <Button
            type="button"
            variant="secondary"
            size="sm"
            icon={Paperclip}
            disabled={disabled}
            onClick={() => inputRef.current?.click()}
          >
            {t('pendingAttachments.add')}
          </Button>
          <p className="text-xs text-text-mute">
            {maxMb === null
              ? t('vehicles:serviceVisitAttachmentUpload.supportedFormatsNoSize')
              : t('vehicles:serviceVisitAttachmentUpload.supportedFormats', { size: maxMb })}
          </p>
          {refusals.length > 0 && (
            <ul role="alert" className="space-y-1 text-sm text-danger">
              {refusals.map((refusal, index) => (
                <li key={index} className="flex flex-wrap gap-1">
                  <span className="font-medium">{refusal.name}</span>
                  <span>{refusal.reason}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}
