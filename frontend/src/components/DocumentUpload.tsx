import { useState, useRef, type ReactElement, type SyntheticEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Upload, X, FileText } from 'lucide-react'
import { useUploadDocument } from '../hooks/queries/useDocuments'
import { actionErrorMessage } from '../utils/httpErrorHandler'
import { applyControlledFieldErrors } from '../utils/apiFormErrors'
import { usePublicSettings } from '../hooks/queries/usePublicSettings'
import { documentMaxBytes, documentMaxMb, megabytes } from '../utils/uploadLimits'
import { Button, Dialog, IconButton, Mono, Field, Input, Select, Textarea } from './ui'

interface DocumentUploadProps {
  vin: string
  onSuccess: () => void
  onClose: () => void
}

export default function DocumentUpload({ vin, onSuccess, onClose }: DocumentUploadProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const uploadMutation = useUploadDocument(vin)
  const publicSettings = usePublicSettings()
  const maxMb = documentMaxMb(publicSettings)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [file, setFile] = useState<File | null>(null)
  const [title, setTitle] = useState('')
  const [documentType, setDocumentType] = useState<string>('')
  const [description, setDescription] = useState('')
  const [dragActive, setDragActive] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const handleDrag = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    if (e.type === 'dragenter' || e.type === 'dragover') {
      setDragActive(true)
    } else if (e.type === 'dragleave') {
      setDragActive(false)
    }
  }

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setDragActive(false)

    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleFile(e.dataTransfer.files[0])
    }
  }

  const handleFileInput = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files[0]) {
      handleFile(e.target.files[0])
    }
  }

  const handleFile = (selectedFile: File) => {
    // Validate file type
    const ext = selectedFile.name.split('.').pop()?.toLowerCase()
    const validExtensions = ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'txt', 'csv', 'jpg', 'jpeg', 'png']

    if (!ext || !validExtensions.includes(ext)) {
      setError(t('documentUpload.misc.invalidFileType'))
      return
    }

    // The server's documents limit; unknown means the server checks alone.
    const maxBytes = documentMaxBytes(publicSettings)
    if (maxBytes !== null && selectedFile.size > maxBytes) {
      setError(t('documentUpload.misc.fileTooLargeLimit', { size: megabytes(maxBytes) }))
      return
    }

    setFile(selectedFile)
    setError(null)

    // Auto-populate title from filename if not set
    if (!title) {
      const fileName = selectedFile.name.replace(/\.[^/.]+$/, '') // Remove extension
      setTitle(fileName)
    }
  }

  const handleSubmit = async (e: SyntheticEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (!file) return

    setUploading(true)
    setError(null)
    setFieldErrors({})

    try {
      const formData = new FormData()
      formData.append('file', file)
      formData.append('title', title)
      if (documentType) formData.append('document_type', documentType)
      if (description) formData.append('description', description)

      await uploadMutation.mutateAsync(formData)

      onSuccess()
      onClose()
    } catch (err) {
      // Render targets: title, document_type, description. `file` has no
      // Field wrapper, so a problem addressed to it must hit the banner.
      const { parsed, attached, unhandled, errorsByField } = applyControlledFieldErrors(err, [
        'title',
        'document_type',
        'description',
      ])
      if (attached.length > 0) {
        setFieldErrors(errorsByField)
      }
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('documentUpload.uploadAction')))
      }
    } finally {
      setUploading(false)
    }
  }

  const formatFileSize = (bytes: number): string => {
    if (bytes === 0) return t('documentUpload.misc.sizeZero')
    const k = 1024
    const sizes = [
      t('documentUpload.misc.unitBytes'),
      t('documentUpload.misc.unitKb'),
      t('documentUpload.misc.unitMb'),
    ]
    const i = Math.floor(Math.log(bytes) / Math.log(k))
    return Math.round(bytes / Math.pow(k, i) * 100) / 100 + ' ' + sizes[i]
  }

  // Closing mid-upload would still fire onSuccess when it lands, so hold off till then.
  const close = (): void => {
    if (!uploading) onClose()
  }

  return (
    <Dialog
      open
      onClose={close}
      title={t('documentUpload.title')}
      closeLabel={t('common:close')}
      size="2xl"
      footer={
        <>
          <Button type="button" variant="secondary" data-dialog-cancel onClick={close} disabled={uploading}>
            {t('common:cancel')}
          </Button>
          {/* Lives outside the form now, so form= keeps it the submit button. */}
          <Button type="submit" form="document-upload-form" variant="primary" icon={Upload} loading={uploading} disabled={uploading || !file || !title}>
            {uploading ? t('documentUpload.uploading') : t('documentUpload.uploadBtn')}
          </Button>
        </>
      }
    >
      <form id="document-upload-form" onSubmit={handleSubmit} className="space-y-4">
        {error && (
          <div className="bg-danger/10 border border-danger rounded-lg p-3">
            <p className="text-sm text-danger">{error}</p>
          </div>
        )}

        {!file ? (
          <div
            className={`border-2 border-dashed rounded-lg p-12 text-center transition-colors ${
              dragActive
                ? 'border-(--accent-line) bg-(--accent-soft)'
                : 'border-border hover:border-(--accent-line)'
            }`}
            onDragEnter={handleDrag}
            onDragLeave={handleDrag}
            onDragOver={handleDrag}
            onDrop={handleDrop}
          >
            <Upload aria-hidden="true" className="w-12 h-12 text-text-mute mx-auto mb-4" />
            <p className="text-text mb-2">
              {t('documentUpload.misc.dragDropPrompt')}
            </p>
            <p className="text-sm text-text-mute mb-4">
              {maxMb === null
                ? t('documentUpload.misc.fileTypesNoSize')
                : t('documentUpload.misc.fileTypes', { size: maxMb })}
            </p>
            <label htmlFor="document-upload-file" className="sr-only">
              {t('documentUpload.misc.selectFile')}
            </label>
            <input
              id="document-upload-file"
              ref={fileInputRef}
              type="file"
              accept=".pdf,.doc,.docx,.xls,.xlsx,.txt,.csv,.jpg,.jpeg,.png"
              onChange={handleFileInput}
              className="hidden"
            />
            <Button type="button" variant="secondary" onClick={() => fileInputRef.current?.click()}>
              {t('documentUpload.misc.selectFile')}
            </Button>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="bg-surface-2 border border-border rounded-lg p-4">
              <div className="flex items-start gap-3">
                <FileText aria-hidden="true" className="w-8 h-8 text-(--accent-fg) flex-shrink-0 mt-1" />
                <div className="flex-1 min-w-0">
                  <p className="text-text font-medium truncate">{file.name}</p>
                  <Mono size="sm" tone="muted">{formatFileSize(file.size)}</Mono>
                </div>
                <IconButton
                  icon={X}
                  label={t('common:remove')}
                  variant="danger"
                  onClick={() => {
                    setFile(null)
                    if (fileInputRef.current) fileInputRef.current.value = ''
                  }}
                />
              </div>
            </div>

            <Field id="title" label={t('documentList.titleLabel')} required error={fieldErrors.title}>
              <Input
                id="title"
                type="text"
                required
                maxLength={200}
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={t('documentUpload.misc.titlePlaceholder')}
              />
            </Field>

            <Field id="document_type" label={t('documentUpload.misc.documentTypeLabel')} error={fieldErrors.document_type}>
              <Select
                id="document_type"
                value={documentType}
                onChange={(e) => setDocumentType(e.target.value)}
                placeholder={t('documentList.selectType')}
                options={[
                  { value: 'Insurance', label: t('documentUpload.misc.typeInsurance') },
                  { value: 'Registration', label: t('documentUpload.misc.typeRegistration') },
                  { value: 'Manual', label: t('documentUpload.misc.typeManual') },
                  { value: 'Receipt', label: t('documentUpload.misc.typeReceipt') },
                  { value: 'Inspection', label: t('documentUpload.misc.typeInspection') },
                  { value: 'Other', label: t('documentUpload.misc.typeOther') },
                ]}
              />
            </Field>

            <Field id="description" label={t('documentList.descriptionLabel')} error={fieldErrors.description}>
              <Textarea
                id="description"
                rows={3}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder={t('documentUpload.misc.descriptionPlaceholder')}
              />
            </Field>
          </div>
        )}
      </form>
    </Dialog>
  )
}
