// How long a sign-in waits for the app shell. The first page after sign-in can take well over the
// default 5 seconds on a stack just started (its client bundles still cold), or with Docker short
// of memory; a test failing there says nothing about the app.
export const SIGN_IN_TIMEOUT = 30_000;
