import { useEffect, useSyncExternalStore } from 'react'

// One app-wide status line for screen readers. A live region only gets read out
// reliably when it's already in the page before its text changes, so anything
// shown on a component's first render (a page's loading screen, a dialog that
// opens loading) says it through here. StatusAnnouncer renders the region.

interface Entry {
  message: string
}

// Newest last. A caller holds one entry for as long as its message stands.
const entries: Entry[] = []
const listeners = new Set<() => void>()

function emit(): void {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function currentMessage(): string | null {
  return entries.at(-1)?.message ?? null
}

function noMessage(): null {
  return null
}

/**
 * Says `message` in the app's status region while the caller is mounted.
 * Null (or empty) says nothing; a change or an unmount takes the old one back.
 * With several callers the newest shows, and the one under it comes back when
 * it goes. With no StatusAnnouncer mounted (a page's own tests) it's a no-op.
 *
 * @param message - What to say, or null for nothing.
 */
export function useStatusAnnouncement(message: string | null): void {
  useEffect(() => {
    if (!message) return
    const entry: Entry = { message }
    entries.push(entry)
    emit()
    return () => {
      entries.splice(entries.indexOf(entry), 1)
      emit()
    }
  }, [message])
}

/**
 * What the status region holds right now. StatusAnnouncer's read.
 *
 * @returns The newest standing message, or null when nobody's saying anything.
 */
export function useAnnouncedStatus(): string | null {
  return useSyncExternalStore(subscribe, currentMessage, noMessage)
}
