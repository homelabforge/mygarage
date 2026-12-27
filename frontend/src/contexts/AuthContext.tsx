import { createContext, useContext, useState, useEffect, useCallback, useRef, ReactNode } from 'react'
import { hashKey, useQueryClient } from '@tanstack/react-query'
import api, {
  AUTH_READ,
  SESSION_WRITE_TIMEOUT_MS,
  clearCSRFToken,
  expireSession,
  getCSRFToken,
  setApiAuthMode,
  setAuthStaleHandler,
  setCSRFToken,
} from '../services/api'
import { fetchPublicSettingRows, publicSettingsQuery } from '../hooks/queries/usePublicSettings'
import type { components } from '../types/api.generated'
import type { UnitSet } from '../types/units'
import { readPublicUnitDefaults, type PublicSetting } from '../utils/publicUnitDefaults'
import { readPublicDefaultCountry } from '../utils/publicCountryDefault'
import { setHouseholdTimeZone } from '../constants/i18n'
import { analyticsCacheOwner, type AnalyticsCacheOwner } from '../utils/analyticsCache'
import { claimOfflineData, forgetOfflineData, ownsOfflineData, releaseOfflineData, watchOfflineOwner } from '../utils/offlineData'
import { quickEntryRedirectKey } from '../utils/quickEntryFirst'
import { PERSONAL_PREFS_SAVED_KEY } from '../utils/personalPrefsPing'

/**
 * The user shape comes from the generated schema, not from a hand-maintained
 * interface. The previous local interface declared
 * `unit_preference?: 'imperial' | 'metric'` and drifted silently: the API
 * freshness gate diffs the generated file, so nothing was watching this one.
 * Migration 093 can now write 'custom', a value that union never admitted.
 */
type User = components['schemas']['UserResponse']

type SignInStatus = 'authenticated' | 'totp_required' | 'enrollment_required'

interface SignInPayload {
  status: SignInStatus
  user?: User
  csrf_token?: string
  recovery_codes?: string[] | null
}

export type LoginOutcome =
  | { status: 'authenticated'; user: User }
  | { status: 'totp_required' }
  | { status: 'enrollment_required' }

export interface RequiredEnrollmentStart {
  secret: string
  otpauthUri: string
}

export interface RequiredEnrollmentComplete {
  user: User
  recoveryCodes: string[]
}

interface AuthContextType {
  user: User | null
  isAuthenticated: boolean
  isAdmin: boolean
  loading: boolean
  authMode: string
  /**
   * The instance-wide default unit set from `/settings/public`, or null when
   * the instance published none this client could parse.
   *
   * Second rung of the unit precedence: an authenticated account's
   * `resolved_units` outrank it, and it outranks the browser-owned legacy
   * localStorage keys. See `useUnitPreference`.
   */
  defaultUnitPrefs: UnitSet | null
  /**
   * Whether `/settings/public` has actually resolved at least once.
   *
   * ★ IT SEPARATES "THE ROW IS ABSENT" FROM "WE NEVER GOT AN ANSWER", which
   * `defaultUnitPrefs === null` alone cannot: the fetch failing and the row
   * being missing or unparseable both land on null. That distinction is
   * load-bearing for a WRITER. `InstanceUnitDefaultsCard` falls back to the
   * imperial preset when it has no published set, which is the right thing to
   * DISPLAY (the server falls back the same way) and the wrong thing to be able
   * to SAVE: its Custom button fires immediately, with no confirmation, so an
   * admin on a UK or metric instance whose boot fetch failed could write US
   * imperial as the instance-wide default for everyone by opening a grid.
   *
   * Never returns to false once true. A later `refreshUser` that fails leaves
   * the last good answer in place rather than blanking a control mid-session,
   * which is the same rule `defaultUnitPrefs` itself follows.
   */
  publicSettingsLoaded: boolean
  /**
   * The instance's `default_country` from `/settings/public` (ISO 3166-1
   * alpha-2), or null when none is set. Last rung of the country precedence:
   * a vehicle's registration country, then the account's country, then this.
   * See `useResolvedCountry`.
   */
  defaultCountry: string | null
  login: (username: string, password: string) => Promise<LoginOutcome>
  verifyLoginCode: (code: string) => Promise<User>
  beginRequiredEnrollment: () => Promise<RequiredEnrollmentStart>
  confirmRequiredEnrollment: (code: string) => Promise<RequiredEnrollmentComplete>
  register: (username: string, email: string, password: string) => Promise<void>
  /**
   * Sign out. Resolves false when the server couldn't be told, and then
   * nothing changes: only the server can clear the session cookie.
   */
  logout: () => Promise<boolean>
  refreshUser: () => Promise<void>
  /**
   * Take the field a `PUT /auth/me` just saved from its reply, so the save shows
   * even when the reload after it fails: a failed reload keeps the old user. Only
   * that field, since the rest of the reply can be older than another save's that
   * landed first. Only for the same account; a sign-out or another sign-in since
   * the request leaves the user alone.
   */
  applySaved: (saved: User, field: keyof User) => void
  /**
   * Refetch `/settings/public` and update the stores it feeds (the shared
   * query every reader selects from, the instance unit defaults and the
   * household time zone). The Settings page awaits it after every save; the
   * Backup tab after a restore; every client calls it on `visibilitychange`,
   * rate-limited.
   */
  refreshPublicSettings: () => Promise<void>
  /**
   * The household time zone from `/settings/public` as REACT STATE, so a
   * consumer (the calendar) re-renders when a refresh changes it. The
   * module-level store in constants/i18n serves non-React code; this mirrors
   * it.
   */
  householdTimeZone: string | null
  /**
   * Whose data is showing right now, as `analyticsCacheOwner` names it, read
   * live. A late callback checks it against the owner it started under and
   * drops its result if they differ. The page may be gone by then, so a value
   * from its last render would be stale (#332).
   */
  currentOwner: () => AnalyticsCacheOwner
  /** The same owner as state, for a page's render: what its offline copies are filed under. */
  offlineOwner: AnalyticsCacheOwner
}

const AuthContext = createContext<AuthContextType | undefined>(undefined)

// A load, login or logout: the three things that decide who's signed in.
interface Operation {
  /** Still the newest one, so it may publish. Asked after every await. */
  current: () => boolean
  /** Become the newest (logout, once the server confirmed). */
  supersede: () => void
  /** Done. Ends the boot spinner if it's still the newest. */
  end: () => void
}

const modeOf = (rows: PublicSetting[]): string => rows.find((s) => s.key === 'auth_mode')?.value || 'none'

const statusOf = (error: unknown): number | undefined =>
  (error as { response?: { status?: number } } | null)?.response?.status

// A login that ends with nobody signed in. No message, so Login.tsx shows its
// generic banner instead of whatever text this would carry.
const nobodySignedIn = (): Error => new Error()

export function AuthProvider({ children }: { children: ReactNode}) {
  const [user, setUser] = useState<User | null>(null)
  const [loading, setLoading] = useState(true)
  const [authMode, setAuthMode] = useState<string>('none')
  const [defaultUnitPrefs, setDefaultUnitPrefs] = useState<UnitSet | null>(null)
  const [defaultCountry, setDefaultCountry] = useState<string | null>(null)
  const [publicSettingsLoaded, setPublicSettingsLoaded] = useState(false)
  const [householdTimeZone, setHouseholdTimeZoneState] = useState<string | null>(null)
  // The tree's client, not the module one, so a test's cache is the one used.
  const queryClient = useQueryClient()

  // One counter orders every load, login and logout. Only the newest may set
  // who's signed in, and anything older just stops. See begin().
  const epochRef = useRef(0)
  // How many are still out, so a refresh knows whether one of them is going to
  // record the mode.
  const inFlightRef = useRef(0)
  // The newest operation's record, and who's waiting for it to end. A dropped
  // one's caller waits here (see newestSettled).
  const newestRef = useRef<{ done: boolean }>({ done: true })
  const wakeRef = useRef(new Set<() => void>())
  // Who's on screen right now. Login and logout read this, not the `user` their
  // closure caught, which can be stale by the time an await comes back.
  const publishedRef = useRef<User | null>(null)
  // Login and logout POSTs both write the session cookie, so they take turns.
  const sessionWriteRef = useRef<Promise<void>>(Promise.resolve())
  // Whose data the query cache holds, so a different account can't read it.
  const cacheOwnerRef = useRef<AnalyticsCacheOwner>(null)
  // The owner of what's published (null with nobody up), for currentOwner(),
  // and the same as state for renders. Set together, always.
  const ownerRef = useRef<AnalyticsCacheOwner>(null)
  const [offlineOwner, setOfflineOwner] = useState<AnalyticsCacheOwner>(null)
  // A second click on Sign out joins the first instead of posting again.
  const logoutInFlightRef = useRef<Promise<boolean> | null>(null)
  // The mode the client last loaded, so a background refresh can spot a change.
  // Null until a load records one: a refresh that beats boot's read has nothing
  // to compare against, and treating that as 'none' loaded the user twice.
  const authModeRef = useRef<string | null>(null)
  // Each field a save changed, per account, in the order the saves landed. A
  // reload that went out before a save can answer after it with what the server
  // held before, so it takes these on top. See applySaved.
  const saveOrderRef = useRef(0)
  const savedFieldsRef = useRef(new Map<string, { order: number; id: number; field: keyof User; value: User[keyof User] }>())
  const lastPublicRefreshRef = useRef(0)
  // Every /settings/public read gets a place in line when it goes out, and only
  // the newest answer so far is used. Answers can land in any order, and a
  // fetchQuery can join a read some page sent before a refresh did.
  const readOrderRef = useRef(0)
  const readPlacesRef = useRef(new WeakMap<Promise<unknown>, number>())
  const appliedRef = useRef<{ place: number; rows: PublicSetting[] } | null>(null)

  // Starts an operation. One that claims takes the next number and is the
  // newest at once. Logout doesn't claim until the server says yes (supersede),
  // so a sign-out that fails drops nothing.
  const begin = useCallback((claim = true): Operation => {
    const record = { done: false }
    let mine = claim ? ++epochRef.current : -1
    inFlightRef.current += 1
    if (claim) newestRef.current = record
    let open = true
    return {
      current: () => epochRef.current === mine,
      supersede: () => {
        mine = ++epochRef.current
        newestRef.current = record
      },
      end: () => {
        if (!open) return
        open = false
        inFlightRef.current -= 1
        record.done = true
        if (epochRef.current === mine) {
          setLoading(false)
          // The mode it recorded shows now, with whoever it set (or nobody).
          // Never sooner: ProtectedRoute sends an enabled mode with nobody set
          // to /login, and /auth/me might not have answered yet.
          setAuthMode(authModeRef.current ?? 'none')
        }
        // Everyone waiting looks again, at whatever is newest now.
        const waiting = [...wakeRef.current]
        wakeRef.current.clear()
        for (const resolve of waiting) resolve()
      },
    }
  }, [])

  // Waits until whichever operation is newest has ended. Every end wakes this
  // to look again, so it never sits behind one that got overtaken while its
  // request hangs. Only a dropped one waits, after its own end, so nothing
  // waits back on it.
  const newestSettled = useCallback(async (): Promise<void> => {
    while (!newestRef.current.done) {
      await new Promise<void>((resolve) => wakeRef.current.add(resolve))
    }
  }, [])

  // Runs `work` once the session write before it has settled, either way.
  const takeTurn = useCallback(<T,>(work: () => Promise<T>): Promise<T> => {
    const run = sessionWriteRef.current.then(work, work)
    sessionWriteRef.current = run.then(
      () => undefined,
      () => undefined,
    )
    return run
  }, [])

  const clearIdentity = useCallback((): void => {
    publishedRef.current = null
    // With sign-in off the copies are the open instance's, whoever's on screen.
    const owner = analyticsCacheOwner(authModeRef.current ?? '', null)
    ownerRef.current = owner
    setOfflineOwner(owner)
    setUser(null)
  }, [])

  const currentOwner = useCallback((): AnalyticsCacheOwner => ownerRef.current, [])

  // Every place a user gets set goes through here, so the offline copies are
  // claimed for that account before any page can read them. (applySaved only
  // changes a field of the account already set, so it doesn't need to.)
  // `current` is asked after the claim too, since the await can outlive the
  // operation. Saves that landed after `since` go on after the claim, so one
  // that lands during it isn't lost. Resolves true when it set the user.
  const adoptUser = useCallback(
    async (owner: AnalyticsCacheOwner, next: User | null, since: number, current: () => boolean): Promise<boolean> => {
      if (!current()) return false
      await claimOfflineData(owner, current)
      if (!current()) return false
      // Another account's pages are still in memory. Drop them before anyone
      // renders. The public settings aren't anyone's, and a mode switch just wrote them.
      if (cacheOwnerRef.current !== null && owner !== null && owner !== cacheOwnerRef.current) {
        const shared = hashKey(publicSettingsQuery.queryKey)
        queryClient.removeQueries({ predicate: (query) => query.queryHash !== shared })
      }
      if (owner !== null) cacheOwnerRef.current = owner
      let shown = next
      if (next !== null) {
        shown = { ...next }
        for (const saved of savedFieldsRef.current.values()) {
          if (saved.order > since && saved.id === next.id) Object.assign(shown, { [saved.field]: saved.value })
        }
      }
      publishedRef.current = shown
      ownerRef.current = owner
      setOfflineOwner(owner)
      setUser(shown)
      return true
    },
    [queryClient],
  )

  // Another tab signed out or in as someone else: this one's showing a
  // session that's gone, so start over from the server.
  useEffect(
    () =>
      watchOfflineOwner((next) => {
        if (next !== cacheOwnerRef.current) window.location.reload()
      }),
    [],
  )

  // Boot's read: a real request unless one is already out (staleTime 0), and it
  // throws on failure so the load's catch still runs. No retry: a failed boot
  // read must reach that catch now, not a second later.
  const fetchPublicSettings = useCallback(
    () => queryClient.fetchQuery({ ...publicSettingsQuery, staleTime: 0, retry: false }),
    [queryClient],
  )

  // The shared query's read that's out right now, if any. Paused counts too: an
  // offline read resumes later and can land after a newer one.
  const pendingQueryRead = useCallback((): Promise<unknown> | undefined => {
    const query = queryClient
      .getQueryCache()
      .find({ queryKey: publicSettingsQuery.queryKey, exact: true })
    return query && query.state.fetchStatus !== 'idle' ? query.promise : undefined
  }, [queryClient])

  // Feeds the stores from these rows unless a later read already did, and hands
  // back whichever rows are current now.
  const applyPublicSettings = useCallback(
    (rows: PublicSetting[], place: number): PublicSetting[] => {
      const applied = appliedRef.current
      if (applied && applied.place > place) return applied.rows
      appliedRef.current = { place, rows }
      // Read BEFORE the auth_mode short-circuit in identify, not after.
      // auth_mode 'none' is the one mode with no user to carry a unit
      // preference, so it is the mode that needs the instance default most.
      setDefaultUnitPrefs(readPublicUnitDefaults(rows))
      setDefaultCountry(readPublicDefaultCountry(rows))
      const zone = rows.find((s) => s.key === 'effective_timezone')?.value ?? null
      setHouseholdTimeZone(zone)
      setHouseholdTimeZoneState(zone)
      lastPublicRefreshRef.current = Date.now()
      // Set from the same payload and in the same order, so nothing can observe
      // "loaded" while `defaultUnitPrefs` still holds the previous answer.
      setPublicSettingsLoaded(true)
      return rows
    },
    [],
  )

  // Boot reads through the shared query, so it fills the cache every reader uses.
  const readBootSettings = useCallback(async (): Promise<PublicSetting[]> => {
    const answer = fetchPublicSettings()
    // fetchQuery may have joined a read that was already out. A refresh gives
    // whatever is out a place when it starts, so a read with no place yet
    // went out after every refresh so far.
    const read = pendingQueryRead()
    let place = read ? readPlacesRef.current.get(read) : undefined
    if (place === undefined) {
      place = ++readOrderRef.current
      if (read) readPlacesRef.current.set(read, place)
    }
    return applyPublicSettings(await answer, place)
  }, [applyPublicSettings, fetchPublicSettings, pendingQueryRead])

  // Every other read is its own GET, never fetchQuery: a refresh after a save
  // has to show the save, and a reload mustn't join a read from before a login.
  // `newest` is false when a later read already landed; `rows` are the newest
  // either way. Throws when the GET fails.
  const readOwnSettings = useCallback(async (): Promise<{ rows: PublicSetting[]; newest: boolean }> => {
    const key = publicSettingsQuery.queryKey
    // A read that's already out went out before this one.
    const older = pendingQueryRead()
    if (older && !readPlacesRef.current.has(older)) {
      readPlacesRef.current.set(older, ++readOrderRef.current)
    }
    const place = ++readOrderRef.current
    const fetched = await fetchPublicSettingRows()
    const rows = applyPublicSettings(fetched, place)
    if (rows !== fetched) return { rows, newest: false }
    queryClient.setQueryData(key, rows)
    // That older read can land after this one and put its answer back.
    if (older) {
      void older.then(
        () => {
          const latest = appliedRef.current
          if (latest) queryClient.setQueryData(key, latest.rows)
        },
        () => {},
      )
    }
    return { rows, newest: true }
  }, [applyPublicSettings, pendingQueryRead, queryClient])

  // Auth mode MUST be resolved from /settings/public BEFORE /auth/me is ever
  // touched. In auth_mode='none' there is no user to load, and probing
  // /auth/me without a cookie returns 401, which used to turn into a hard
  // redirect to /login, bouncing the user off the app (bug #98). A previous
  // revision fired both calls in parallel to shave bootstrap latency; that
  // reintroduced the bounce, so the gating is deliberate and load-bearing.
  // The authMode state waits for the end of the operation (see begin), so
  // nothing renders an enabled mode with nobody set yet.
  const recordMode = useCallback((mode: string): void => {
    authModeRef.current = mode
    // Mirror into the api module so the 401 policy can skip the /login
    // redirect when auth is disabled (bug #98).
    setApiAuthMode(mode)
  }, [])

  // Who's signed in under `mode`, for `op`. The server only answers null with
  // sign-in off, so a null rereads the settings and tries once more inside this
  // same operation (never a nested load, which used to end up waiting on
  // itself). Resolves with who it set (null for nobody), or undefined when it
  // set nothing. A failed /auth/me throws. A `tentative` mode is login's guess
  // when its settings read failed: it only goes on record once a user says
  // sign-in's on, since a newer load that can't read the settings falls back
  // to whatever's on record.
  const identify = useCallback(
    async (
      op: Operation,
      firstMode: string,
      readMe: () => Promise<User | null>,
      tentative = false,
    ): Promise<User | null | undefined> => {
      let mode = firstMode
      let guess = tentative
      for (let attempt = 0; ; attempt++) {
        if (!guess) recordMode(mode)
        if (mode === 'none') {
          // A user left over from before sign-in was turned off means nothing
          // now. The copies belong to the open instance then, so they're 'local'.
          return (await adoptUser(analyticsCacheOwner(mode, null), null, saveOrderRef.current, op.current))
            ? null
            : undefined
        }
        const since = saveOrderRef.current
        const me = await readMe()
        if (!op.current()) return undefined
        if (me !== null || attempt === 1) {
          if (guess) recordMode(mode)
          return (await adoptUser(analyticsCacheOwner(mode, me?.id), me, since, op.current)) ? me : undefined
        }
        let rows: PublicSetting[]
        try {
          rows = (await readOwnSettings()).rows
        } catch {
          return undefined
        }
        if (!op.current()) return undefined
        mode = modeOf(rows)
        guess = false
      }
    },
    [adoptUser, readOwnSettings, recordMode],
  )

  // Tagged, so a 401 here is ours to judge: an old read's 401 mustn't sign
  // out a session that came after it.
  const readMe = useCallback(
    async (): Promise<User | null> => (await api.get<User | null>('/auth/me', { [AUTH_READ]: true })).data ?? null,
    [],
  )

  // Load who's signed in (boot, refreshUser, a mode change): settings first,
  // then the user.
  const runLoad = useCallback(
    async (source: 'boot' | 'reload'): Promise<void> => {
      const op = begin()
      try {
        let mode: string | null
        try {
          mode = modeOf(source === 'boot' ? await readBootSettings() : (await readOwnSettings()).rows)
        } catch {
          // Boot goes on a refresh that already landed, else keeps what's
          // showing. A reload goes on the mode it already has, never the newest
          // rows: those can be the very snapshot that sent it here.
          const applied = appliedRef.current
          mode =
            source === 'reload' && authModeRef.current !== null
              ? authModeRef.current
              : applied
                ? modeOf(applied.rows)
                : null
        }
        if (mode !== null && op.current()) await identify(op, mode, readMe)
      } catch (error: unknown) {
        // The newest word is that the cookie's dead. Anything else keeps what's showing.
        if (statusOf(error) === 401 && op.current()) {
          clearIdentity()
          expireSession()
        }
      } finally {
        op.end()
      }
      // Something newer dropped this one. Callers (a mode switch, the link
      // page) expect the newest answer once this resolves.
      if (!op.current()) await newestSettled()
    },
    [begin, clearIdentity, identify, newestSettled, readBootSettings, readMe, readOwnSettings],
  )

  // Load user info on mount (cookie-based auth)
  useEffect(() => {
    void runLoad('boot')
  }, [runLoad])

  // Refetch the public settings and reload who's signed in if the mode moved.
  const refreshPublicSettings = useCallback(async (): Promise<void> => {
    let read: { rows: PublicSetting[]; newest: boolean }
    try {
      read = await readOwnSettings()
    } catch {
      // Keep the current values. The server stays authoritative for every
      // date it fills in or judges; the browser catches up on the next
      // successful refetch or reload.
      return
    }
    // A newer read already landed, and whoever sent it deals with the mode.
    if (!read.newest) return
    const known = authModeRef.current
    // No mode yet while boot's load is still out: it records one and loads
    // the user itself. With none out (boot failed) this is the first answer.
    const reload = known === null ? inFlightRef.current === 0 : modeOf(read.rows) !== known
    // Sign-in got turned on or off somewhere else. The load reads the settings
    // again itself, so a stale snapshot only ever sends it for a fresh look.
    if (reload) await runLoad('reload')
  }, [readOwnSettings, runLoad])

  // Another client (or a restore) can change the household zone while this
  // tab sits in the background: refetch when the document becomes visible,
  // at most once per 60 seconds (plan 4.5.1).
  useEffect(() => {
    const onVisibilityChange = () => {
      if (document.visibilityState !== 'visible') return
      if (Date.now() - lastPublicRefreshRef.current < 60_000) return
      // Stamp before the async call so a second event in the same tick
      // cannot pass the check while the first fetch is still in flight.
      lastPublicRefreshRef.current = Date.now()
      void refreshPublicSettings()
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => document.removeEventListener('visibilitychange', onVisibilityChange)
  }, [refreshPublicSettings])

  // Another tab saved a preference. The ping names nobody, so the reload asks the
  // server whose cookie this is, and loading stays false so open forms stay put.
  // Refs, because a stale closure could still think nobody's signed in.
  useEffect(() => {
    const onStorage = (event: StorageEvent): void => {
      if (event.key !== PERSONAL_PREFS_SAVED_KEY || event.newValue === null) return
      if (event.storageArea !== localStorage) return
      const mode = authModeRef.current
      if (publishedRef.current === null || (mode !== 'local' && mode !== 'oidc')) return
      void runLoad('reload')
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [runLoad])

  // A write came back requires_sign_in while we think auth is on, so somebody
  // turned it off. Reread the public settings, at most once every 10 seconds.
  const lastStaleRefreshRef = useRef<number | null>(null)
  useEffect(() => {
    setAuthStaleHandler(() => {
      const now = Date.now()
      if (lastStaleRefreshRef.current !== null && now - lastStaleRefreshRef.current < 10_000) return
      lastStaleRefreshRef.current = now
      void refreshPublicSettings()
    })
    return () => setAuthStaleHandler(null)
  }, [refreshPublicSettings])

  // Sign out. Takes its turn at the cookie, then runs entirely inside it.
  const logout = useCallback((): Promise<boolean> => {
    if (logoutInFlightRef.current) return logoutInFlightRef.current
    const pending = takeTurn(async (): Promise<boolean> => {
      // Counted, but not the newest until the server says yes: a sign-out that
      // fails leaves every load and login going.
      const op = begin(false)
      try {
        try {
          await api.post('/auth/logout', undefined, { timeout: SESSION_WRITE_TIMEOUT_MS })
        } catch (error: unknown) {
          // Only the server can clear the HttpOnly cookie. If it never heard us,
          // we're still signed in, and pretending otherwise hands the browser back
          // to this account once it's online. A 401 means the session's gone already.
          if (statusOf(error) !== 401) {
            console.error('Logout error:', error)
            return false
          }
        }
        // Anything that went out while the POST was out is about a session that's over.
        op.supersede()
        // Clear QE session flag before nulling user so its id is still around
        const shown = publishedRef.current
        if (shown) sessionStorage.removeItem(quickEntryRedirectKey(shown.id))
        clearIdentity()
        clearCSRFToken() // Clear CSRF token on logout (Security Enhancement v2.10.0)
        // The next account on this browser mustn't find any of this one's data.
        // Marker first, so a tab closed halfway leaves copies nobody owns.
        releaseOfflineData()
        queryClient.clear()
        cacheOwnerRef.current = null
        // Not awaited: it holds the cookie queue otherwise, and only an older
        // service worker gives it anything to wait on.
        forgetOfflineData()
        return true
      } finally {
        op.end()
      }
    }).finally(() => {
      logoutInFlightRef.current = null
    })
    logoutInFlightRef.current = pending
    return pending
  }, [begin, clearIdentity, queryClient, takeTurn])

  // Login/register deliberately do NOT catch-and-rewrap. The original AxiosError
  // (with its `.response.data.detail`, an array on a 422) has to reach the
  // caller intact: Login.tsx/Register.tsx call `applyServerErrors`, which needs
  // a real AxiosError for `parseApiError` to populate `fieldErrors`.
  const storeSignInCsrf = (token: string | undefined): unknown => {
    try {
      if (!token) throw new Error('Failed to initialize session. Please try again or check browser settings.')
      setCSRFToken(token)
      if (getCSRFToken() !== token) {
        console.error('[Auth] Failed to store CSRF token in sessionStorage')
        throw new Error('Failed to initialize session. Please try again or check browser settings.')
      }
      return null
    } catch (error: unknown) {
      return error
    }
  }

  const submitSignIn = (
    url: string,
    body: unknown,
  ): Promise<{ data: SignInPayload; csrfFailure: unknown; operation: Operation | null }> => {
    // Every sign-in step takes its turn at the cookie. A step with no answer
    // at all also takes whoever's up down: the server may have set the new
    // cookie, so neither identity nor the offline marker can be trusted.
    return takeTurn(async () => {
      const response = await api.post(url, body, { timeout: SESSION_WRITE_TIMEOUT_MS })
      const data = response.data as SignInPayload
      if (data.status !== 'authenticated') {
        return { data, csrfFailure: null as unknown, operation: null }
      }
      const csrfFailure = storeSignInCsrf(data.csrf_token)
      // Claim the operation before this turn releases the cookie queue. A
      // logout queued behind this POST must then supersede this sign-in, not
      // race it into publishing an account after the sign-out.
      return { data, csrfFailure, operation: begin() }
    }).catch((error: unknown) => {
      if (statusOf(error) === undefined && authModeRef.current !== 'none') {
        // Reads already out answer for a cookie that may be gone, so this takes
        // over from them, like a logout. With no mode on record yet, boot hasn't
        // asked who's in, and taking over would lose the mode it's reading.
        const op = authModeRef.current === null ? null : begin()
        clearIdentity()
        releaseOfflineData()
        op?.end()
      }
      throw error
    })
  }

  const completeAuthenticatedSignIn = async (
    data: SignInPayload,
    csrfFailure: unknown,
    op: Operation | null,
  ): Promise<{ user: User; recoveryCodes: string[] | null }> => {
    if (op === null) throw nobodySignedIn()
    // The final response names the account whose session cookie was just set.
    const account: number | null = data.user?.id ?? null
    let shown: User | null | undefined
    let failure: unknown = null
    try {
      // A sign-out or another sign-in queued behind this POST is part of the
      // same cookie turn. Let it settle before publishing this account, so a
      // completed sign-out can still supersede this sign-in.
      await sessionWriteRef.current
      if (!op.current()) throw nobodySignedIn()
      // The browser holds this account's cookie now, so another account on
      // screen is wrong from here on, whatever happens next.
      const before = publishedRef.current
      if (before !== null && account !== null && before.id !== account) clearIdentity()
      // Nothing answered under this cookie may be filed as whoever the marker
      // named, so it goes unless it names this account already, whoever this
      // tab had up. Other tabs follow it.
      if (authModeRef.current !== 'none' && (account === null || !ownsOfflineData(String(account)))) {
        releaseOfflineData()
      }
      if (csrfFailure) throw csrfFailure
      let mode: string
      let guessed = false
      try {
        mode = modeOf((await readOwnSettings()).rows)
      } catch {
        // The server takes a form login in any mode, so guess: a null or the
        // next refresh puts it right.
        const applied = appliedRef.current
        const known = applied ? modeOf(applied.rows) : 'none'
        mode = known === 'none' ? 'local' : known
        guessed = true
      }
      // Only this login's account counts. Until the new cookie's applied the
      // old one can still go out, and that answers for whoever was up before.
      const readMine = async (): Promise<User | null> => {
        const me = await readMe()
        if (me !== null && account !== null && me.id !== account) throw nobodySignedIn()
        return me
      }
      // Retry once if the cookie isn't there yet, unless something newer took over.
      const readMeOnceMore = async (): Promise<User | null> => {
        try {
          return await readMine()
        } catch (error: unknown) {
          await new Promise((resolve) => setTimeout(resolve, 50))
          if (!op.current()) throw error
          return await readMine()
        }
      }
      if (op.current()) shown = await identify(op, mode, readMeOnceMore, guessed)
    } catch (error: unknown) {
      failure = error
    } finally {
      op.end()
    }

    if (op.current()) {
      if (shown && (account === null || shown.id === account)) {
        return { user: shown, recoveryCodes: data.recovery_codes ?? null }
      }
      // Nothing confirmed this login, so nothing of it stays. Signing in again
      // as the account already up keeps it up, unless the cookie's dead (401).
      const now = publishedRef.current
      if (now === null || account === null || now.id !== account) clearIdentity()
      if (statusOf(failure) === 401) {
        clearIdentity()
        expireSession()
      }
      throw failure ?? nobodySignedIn()
    }
    // Something newer took over (a mode switch, another login). Say how it
    // ended, so Login.tsx only moves on when it's this account.
    await newestSettled()
    const now = publishedRef.current
    if (now !== null && account !== null && now.id === account) {
      return { user: now, recoveryCodes: data.recovery_codes ?? null }
    }
    throw failure ?? nobodySignedIn()
  }

  const login = async (username: string, password: string): Promise<LoginOutcome> => {
    const { data, csrfFailure, operation } = await submitSignIn('/auth/login', { username, password })
    if (data.status !== 'authenticated') return { status: data.status }
    const { user } = await completeAuthenticatedSignIn(data, csrfFailure, operation)
    return { status: 'authenticated', user }
  }

  const verifyLoginCode = async (code: string): Promise<User> => {
    const { data, csrfFailure, operation } = await submitSignIn('/auth/login/2fa', { code })
    if (data.status !== 'authenticated') throw nobodySignedIn()
    const { user } = await completeAuthenticatedSignIn(data, csrfFailure, operation)
    return user
  }

  const beginRequiredEnrollment = async (): Promise<RequiredEnrollmentStart> => {
    const response = await api.post(
      '/auth/login/enroll',
      undefined,
      { timeout: SESSION_WRITE_TIMEOUT_MS },
    )
    return {
      secret: response.data.secret,
      otpauthUri: response.data.otpauth_uri,
    }
  }

  const confirmRequiredEnrollment = async (
    code: string,
  ): Promise<RequiredEnrollmentComplete> => {
    const { data, csrfFailure, operation } = await submitSignIn('/auth/login/enroll/confirm', { code })
    if (data.status !== 'authenticated') throw nobodySignedIn()
    const { user, recoveryCodes } = await completeAuthenticatedSignIn(data, csrfFailure, operation)
    return { user, recoveryCodes: recoveryCodes ?? [] }
  }

  const register = async (username: string, email: string, password: string) => {
    await api.post('/auth/register', { username, email, password })
    // Registration successful - user needs to login
  }

  const refreshUser = useCallback(() => runLoad('reload'), [runLoad])

  const applySaved = useCallback((saved: User, field: keyof User) => {
    savedFieldsRef.current.set(`${saved.id}:${String(field)}`, {
      order: ++saveOrderRef.current,
      id: saved.id,
      field,
      value: saved[field],
    })
    const shown = publishedRef.current
    if (shown !== null && shown.id === saved.id) publishedRef.current = { ...shown, [field]: saved[field] }
    setUser((current) =>
      current !== null && current.id === saved.id ? { ...current, [field]: saved[field] } : current
    )
  }, [])

  const value = {
    user,
    isAuthenticated: !!user,
    isAdmin: user?.is_admin || false,
    loading,
    authMode,
    defaultUnitPrefs,
    defaultCountry,
    publicSettingsLoaded,
    login,
    verifyLoginCode,
    beginRequiredEnrollment,
    confirmRequiredEnrollment,
    register,
    logout,
    refreshUser,
    applySaved,
    refreshPublicSettings,
    householdTimeZone,
    currentOwner,
    offlineOwner,
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const context = useContext(AuthContext)
  if (context === undefined) {
    throw new Error('useAuth must be used within an AuthProvider')
  }
  return context
}
