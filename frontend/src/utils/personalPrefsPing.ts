/**
 * The localStorage key a signed-in preference save writes, so the browser's
 * other open tabs reload the account and show the change too. It only ever
 * holds the time and a random part, no account data. It lives here because
 * AuthContext listens for it and the saving hook already imports AuthContext.
 */
export const PERSONAL_PREFS_SAVED_KEY = 'mygarage:personal-prefs-saved'
