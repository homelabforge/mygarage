import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useState, type ReactElement } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import PendingAttachments from '../PendingAttachments'
import type { PendingFile } from '../../utils/attachmentFile'

// Files picked or read before a record exists, attached once it's saved.
// The picker only takes what the attachment upload takes.

const MB = 1024 * 1024

const publicSettings = vi.hoisted(() => ({ values: {} as Record<string, string> }))
vi.mock('../../hooks/queries/usePublicSettings', () => ({ usePublicSettings: () => publicSettings.values }))

// The global mock hands back the bare key, which says nothing about the size or
// the types in a hint. A test that reads them turns `english` on and gets the shipped en text.
const i18nMock = vi.hoisted(() => ({ english: false }))
vi.mock('react-i18next', async () => {
  const { enT } = await import('@/__tests__/i18nEn')
  const en = enT('forms')
  const t = (key: string, options?: Record<string, unknown>): string => (i18nMock.english ? en(key, options) : key)
  return {
    useTranslation: () => ({ t, i18n: { language: 'en', changeLanguage: () => Promise.resolve() } }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

beforeEach(() => {
  publicSettings.values = { upload_max_bytes: String(10 * MB) }
  i18nMock.english = false
})

/** Holds the list the way a form does, and hands each change to the spy too. */
function Harness({ initial = [], onChange }: { initial?: PendingFile[]; onChange: (next: PendingFile[]) => void }): ReactElement {
  const [files, setFiles] = useState(initial)
  return (
    <PendingAttachments
      files={files}
      onChange={(next) => {
        setFiles(next)
        onChange(next)
      }}
      attachLabel={(name) => `attach ${name}`}
      notAttachableLabel={(name) => `cannot attach ${name}`}
    />
  )
}

/** A file whose size reads as `bytes` without allocating them. */
function sized(name: string, type: string, bytes: number): File {
  const file = new File(['x'], name, { type })
  Object.defineProperty(file, 'size', { value: bytes })
  return file
}

// applyAccept off, so the component's own check is what refuses, not user-event's accept filter.
const pick = async (...files: File[]): Promise<void> => {
  const user = userEvent.setup({ applyAccept: false })
  await user.upload(screen.getByLabelText('pendingAttachments.add'), files)
}

describe('PendingAttachments', () => {
  it('refuses a HEIC pick with the reason', async () => {
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    await pick(new File(['heic'], 'IMG_0412.HEIC', { type: 'image/heic' }))

    expect(screen.getByText('vehicles:serviceVisitAttachmentUpload.errorInvalidType')).toBeInTheDocument()
    expect(screen.getByText('IMG_0412.HEIC')).toBeInTheDocument()
    expect(onChange).not.toHaveBeenCalled()
    expect(document.getElementById('attach-file-0')).toBeNull()
  })

  it('refuses a file over 10 MB', async () => {
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    await pick(sized('scan.pdf', 'application/pdf', 10 * MB + 1))

    expect(screen.getByText('vehicles:serviceVisitAttachmentUpload.errorTooLarge')).toBeInTheDocument()
    expect(onChange).not.toHaveBeenCalled()

    // 10 MB on the dot is what the server takes.
    await pick(sized('scan.pdf', 'application/pdf', 10 * MB))
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('vehicles:serviceVisitAttachmentUpload.errorTooLarge')).toBeNull()
  })

  it('goes by the limit the server serves, and leaves the size to it when unknown', async () => {
    publicSettings.values = { upload_max_bytes: String(20 * MB) }
    const onChange = vi.fn()
    const { unmount } = render(<Harness onChange={onChange} />)
    await pick(sized('scan.pdf', 'application/pdf', 15 * MB))
    expect(onChange).toHaveBeenCalledTimes(1)
    unmount()

    publicSettings.values = {}
    render(<Harness onChange={onChange} />)
    await pick(sized('scan.pdf', 'application/pdf', 25 * MB))
    expect(onChange).toHaveBeenCalledTimes(2)
  })

  it('names the types and the served size it takes before a pick', () => {
    i18nMock.english = true
    publicSettings.values = { upload_max_bytes: String(20 * MB) }
    render(<Harness onChange={vi.fn()} />)
    expect(screen.getByText('Supported formats: JPG, JPEG, PNG, GIF, PDF (max 20MB)')).toBeInTheDocument()
  })

  it('names the types and no size while the limit is unknown', () => {
    i18nMock.english = true
    publicSettings.values = {}
    render(<Harness onChange={vi.fn()} />)
    expect(screen.getByText('Supported formats: JPG, JPEG, PNG, GIF, PDF')).toBeInTheDocument()
    expect(screen.queryByText(/max/)).not.toBeInTheDocument()
  })

  it('refuses a .pdf named file whose type is image/heic', async () => {
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    await pick(new File(['heic'], 'receipt.pdf', { type: 'image/heic' }))

    expect(screen.getByText('vehicles:serviceVisitAttachmentUpload.errorInvalidType')).toBeInTheDocument()
    expect(onChange).not.toHaveBeenCalled()
  })

  it('refuses a file with no allowed extension even when its type is allowed', async () => {
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    await pick(new File(['jpeg'], 'receipt', { type: 'image/jpeg' }))

    expect(screen.getByText('vehicles:serviceVisitAttachmentUpload.errorInvalidType')).toBeInTheDocument()
    expect(onChange).not.toHaveBeenCalled()
  })

  it('refuses a file typed image/jpg, which the server does not take', async () => {
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    await pick(new File(['jpeg'], 'receipt.jpg', { type: 'image/jpg' }))

    expect(screen.getByText('vehicles:serviceVisitAttachmentUpload.errorInvalidType')).toBeInTheDocument()
    expect(onChange).not.toHaveBeenCalled()
  })

  it('queues a .jpg with an empty type as image/jpeg', async () => {
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    await pick(new File(['jpeg'], 'receipt.jpg', { type: '' }))

    expect(onChange).toHaveBeenCalledTimes(1)
    const [queued] = onChange.mock.calls[0][0] as PendingFile[]
    expect(queued.file.type).toBe('image/jpeg')
    expect(queued.file.name).toBe('receipt.jpg')
    expect(queued).toMatchObject({ attachable: true, attach: true })
  })

  it('adds a PDF ticked', async () => {
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    const pdf = new File(['%PDF-1.4'], 'receipt.pdf', { type: 'application/pdf' })
    await pick(pdf)

    expect(onChange).toHaveBeenCalledWith([{ file: pdf, attachable: true, attach: true }])
    const tick = document.getElementById('attach-file-0') as HTMLInputElement
    expect(tick.checked).toBe(true)
    expect(screen.getByLabelText('attach receipt.pdf')).toBe(tick)
  })

  it('untick and remove', async () => {
    const onChange = vi.fn()
    const first = new File(['a'], 'first.pdf', { type: 'application/pdf' })
    const second = new File(['b'], 'second.png', { type: 'image/png' })
    render(
      <Harness
        onChange={onChange}
        initial={[
          { file: first, attachable: true, attach: true },
          { file: second, attachable: true, attach: true },
        ]}
      />
    )

    fireEvent.click(document.getElementById('attach-file-0') as HTMLInputElement)
    expect(onChange).toHaveBeenLastCalledWith([
      { file: first, attachable: true, attach: false },
      { file: second, attachable: true, attach: true },
    ])
    expect((document.getElementById('attach-file-0') as HTMLInputElement).checked).toBe(false)

    fireEvent.click(screen.getAllByRole('button', { name: 'pendingAttachments.remove' })[1])
    expect(onChange).toHaveBeenLastCalledWith([{ file: first, attachable: true, attach: false }])
    expect(screen.queryByLabelText('attach second.png')).toBeNull()
    expect(screen.getByLabelText('attach first.pdf')).toBeInTheDocument()
  })

  it("shows a read file it can't attach with the form's note and no tick", () => {
    const heic = new File(['heic'], 'IMG_0412.HEIC', { type: 'image/heic' })
    render(<Harness onChange={vi.fn()} initial={[{ file: heic, attachable: false, attach: true }]} />)

    expect(screen.getByTestId('file-not-attachable')).toHaveTextContent('cannot attach IMG_0412.HEIC')
    expect(document.getElementById('attach-file-0')).toBeNull()
  })

  it('shows only the rows when the picker is off, and nothing when there are none', () => {
    const pdf = new File(['%PDF-1.4'], 'receipt.pdf', { type: 'application/pdf' })
    const { container, rerender } = render(
      <PendingAttachments
        files={[{ file: pdf, attachable: true, attach: true }]}
        onChange={vi.fn()}
        showPicker={false}
        attachLabel={(name) => `attach ${name}`}
        notAttachableLabel={(name) => `cannot attach ${name}`}
      />
    )
    expect(screen.getByLabelText('attach receipt.pdf')).toBeInTheDocument()
    expect(screen.queryByLabelText('pendingAttachments.add')).toBeNull()

    rerender(
      <PendingAttachments
        files={[]}
        onChange={vi.fn()}
        showPicker={false}
        attachLabel={(name) => `attach ${name}`}
        notAttachableLabel={(name) => `cannot attach ${name}`}
      />
    )
    expect(container).toBeEmptyDOMElement()
  })
})
