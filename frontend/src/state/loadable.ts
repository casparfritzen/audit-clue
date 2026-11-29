/**
 * `Loadable<T>` models every async surface with explicit loading, value and error states.
 * `data` may stay set during a refresh or after a failed refresh so the operator keeps context.
 */

export interface Loadable<T> {
  status: "idle" | "loading" | "ready" | "error";
  data: T | null;
  error: string | null;
}

/** Nothing requested yet. */
export function idle<T>(): Loadable<T> {
  return { status: "idle", data: null, error: null };
}

/** Request in flight. Pass the previous value to keep it visible while refreshing. */
export function loading<T>(previous: T | null = null): Loadable<T> {
  return { status: "loading", data: previous, error: null };
}

/** Request succeeded. */
export function ready<T>(data: T): Loadable<T> {
  return { status: "ready", data, error: null };
}

/** Request failed. Pass the previous value to keep stale data next to the error. */
export function failed<T>(error: string, previous: T | null = null): Loadable<T> {
  return { status: "error", data: previous, error };
}
