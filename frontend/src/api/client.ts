import type { ErrorCode, ValidationIssue } from "./contract.gen";
import { translate } from "@/i18n/locale";
import { readCookie } from "@/lib/cookies";

export const CSRF_COOKIE = "faststudio_csrftoken";
export const CSRF_HEADER = "X-FastStudio-CSRF";

/**
 * What to do with a write that met `401 not_authenticated` after asking the
 * admin to sign in again: `retry` (same account), `discard` (another
 * account signed in) or `cancel` (the usual "session ended" flow).
 */
export type ReauthOutcome = "retry" | "discard" | "cancel";

/** Client-side codes in addition to the server's `ErrorCode`s. */
export type ClientErrorCode = ErrorCode | "network_error" | "session_ending";

/** A failed API call, carrying the contract's error body. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: ClientErrorCode,
    message: string,
    readonly details: ValidationIssue[] | null = null,
    /**
     * The `Retry-After` header in seconds (sent with a spent rate limit,
     * ADR-0031 §3), or null without one or when it is not delta-seconds.
     */
    readonly retryAfter: number | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export interface ApiClientOptions {
  apiUrl: string;
  fetch?: typeof fetch;
  /** Called once per `401 not_authenticated` (expired or revoked session). */
  onUnauthorized?: () => void;
  /**
   * Asked when a write gets `401 not_authenticated`: `retry` resends it once,
   * `discard` fails it quietly, `cancel` runs `onUnauthorized`.
   */
  reauthenticate?: () => Promise<ReauthOutcome>;
  /**
   * How long a session-ending POST may take before it is given up
   * (`network_error`), so a server that never answers cannot keep every
   * other request blocked. Default 30 s.
   */
  sessionEndTimeoutMs?: number;
  /** Builds the request for `upload()` (tests pass a fake). */
  createXhr?: () => XMLHttpRequest;
  /**
   * The locale sent as `Accept-Language` on every call (ADR-0025 §2), read
   * per request so a switch applies at once. Omitted: the browser's own header.
   */
  locale?: () => string;
}

export interface UploadOptions {
  /** Cancels the upload (the promise rejects with an `AbortError`). */
  signal?: AbortSignal;
  /** Bytes sent so far, and the total. */
  onProgress?: (loaded: number, total: number) => void;
}

/** The header carrying an upload's original name, percent-encoded UTF-8 (ADR-0023 §5). */
export const FILENAME_HEADER = "X-FastStudio-Filename";

/** Query parameters; `undefined` values are skipped. */
export type QueryParams = Record<string, string | number | undefined>;

export interface GetOptions {
  params?: QueryParams;
  /** Cancels the request (TanStack Query passes one to every queryFn). */
  signal?: AbortSignal;
}

export interface ApiClient {
  get<T>(path: string, options?: GetOptions): Promise<T>;
  post<T>(path: string, body?: unknown): Promise<T>;
  patch<T>(path: string, body?: unknown): Promise<T>;
  delete<T = undefined>(path: string): Promise<T>;
  /**
   * POST a request that ends or replaces the session (logout, sign out
   * everywhere, a password change). With `session_idle_timeout` any response
   * may renew the session cookie, and a late one must not bring the session
   * back, so: every request in flight is aborted and awaited first, and until
   * this POST settles every other request fails at once without being sent
   * (`network_error`). Callers cancel their query retries first.
   */
  endSession<T = undefined>(path: string, body?: unknown): Promise<T>;
  /**
   * POST a file as the raw body, its name in `X-FastStudio-Filename`, with
   * upload progress (XMLHttpRequest: fetch reports none). A `401` asks the
   * admin to sign in again in place, like any write (`reauthenticate`), and
   * the same file is sent once more on `retry`.
   */
  upload<T>(path: string, file: Blob, name: string, options?: UploadOptions): Promise<T>;
}

/** Writes that start or end a session: a 401 there is never retried. */
export const LOGIN_PATH = "/auth/login";
export const LOGOUT_PATH = "/auth/logout";
export const SIGN_OUT_EVERYWHERE_PATH = "/auth/sign-out-everywhere";
export const PASSWORD_PATH = "/auth/password";
const SESSION_PATHS = new Set([LOGIN_PATH, LOGOUT_PATH, SIGN_OUT_EVERYWHERE_PATH]);

function isErrorBody(
  value: unknown,
): value is { error: { code: ErrorCode; message: string; details: ValidationIssue[] | null } } {
  if (typeof value !== "object" || value === null || !("error" in value)) return false;
  const error = value.error;
  return (
    typeof error === "object" &&
    error !== null &&
    typeof (error as { code?: unknown }).code === "string" &&
    typeof (error as { message?: unknown }).message === "string"
  );
}

/**
 * `Retry-After` as whole seconds, or null. FastStudio sends delta-seconds
 * only; an HTTP date or anything else is ignored.
 */
export function parseRetryAfter(value: string | null): number | null {
  if (value === null) return null;
  const text = value.trim();
  if (!/^\d{1,9}$/.test(text)) return null;
  return Number(text);
}

/** `?a=1&b=2` from `params` (undefined values are left out), or "" when empty. */
export function queryString(params: QueryParams | undefined): string {
  if (params === undefined) return "";
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) search.append(key, String(value));
  }
  const text = search.toString();
  return text === "" ? "" : `?${text}`;
}

/**
 * Create the JSON API client.
 *
 * Every unsafe request carries the CSRF token from the `faststudio_csrftoken`
 * cookie (double submit); cookies are sent only to the same origin.
 */
export function createApiClient(options: ApiClientOptions): ApiClient {
  const doFetch = options.fetch ?? globalThis.fetch.bind(globalThis);
  const sessionEndTimeoutMs = options.sessionEndTimeoutMs ?? 30_000;
  const inFlight = new Map<AbortController, Promise<unknown>>();
  let closing = 0;
  /** In-place sign-ins in progress: only their login may pass a closed gate. */
  let reauthing = 0;
  /** The previous endSession(): a second one waits instead of aborting its POST. */
  let ending: Promise<unknown> = Promise.resolve();

  /** Abort every request in flight and wait until each has settled. */
  async function drain(): Promise<void> {
    const settling = [...inFlight].map(([controller, settled]) => {
      controller.abort();
      return settled;
    });
    await Promise.all(settling);
  }

  /** A timer that aborts `controller` after the session-end timeout. */
  function deadline(controller: AbortController): () => void {
    const timer = setTimeout(() => {
      controller.abort(new DOMException("timeout", "TimeoutError"));
    }, sessionEndTimeoutMs);
    return () => {
      clearTimeout(timer);
    };
  }

  /** Fetch with our own abort controller, also following the caller's signal. */
  function tracked(url: string, init: RequestInit, signal: AbortSignal | undefined) {
    const controller = new AbortController();
    const follow = () => {
      controller.abort(signal?.reason);
    };
    if (signal?.aborted === true) follow();
    else signal?.addEventListener("abort", follow, { once: true });
    const pending = doFetch(url, { ...init, signal: controller.signal });
    const settled = pending.then(
      () => undefined,
      () => undefined,
    );
    inFlight.set(controller, settled);
    void settled.then(() => {
      inFlight.delete(controller);
      signal?.removeEventListener("abort", follow);
    });
    return { pending, controller, aborted: () => controller.signal.aborted };
  }

  async function request<T>(
    method: string,
    path: string,
    body?: unknown,
    getOptions: GetOptions = {},
    retried = false,
    endingSession = false,
  ): Promise<T> {
    const { params, signal } = getOptions;
    // Nothing may reach the server (and renew the old cookie) while a session
    // ends. The in-place sign-in's login is the exception: it starts a new
    // session and never renews the old one, and a queued sign-out still runs
    // after it. Any other login (e.g. the login page) waits like the rest.
    if (closing > 0 && !endingSession && !(path === LOGIN_PATH && reauthing > 0)) {
      throw new ApiError(0, "session_ending", translate().t("api.sessionEnding"));
    }
    const headers = new Headers({ accept: "application/json" });
    const locale = options.locale?.();
    if (locale !== undefined) headers.set("accept-language", locale);
    if (method !== "GET") {
      const token = readCookie(CSRF_COOKIE);
      if (token !== undefined) headers.set(CSRF_HEADER, token);
    }
    const init: RequestInit = { method, headers, credentials: "same-origin" };
    if (body !== undefined) {
      headers.set("content-type", "application/json");
      init.body = JSON.stringify(body);
    }
    let response: Response;
    // Session-ending calls never pass a signal of their own (endSession() uses
    // {}); their deadline covers the headers and the body.
    const call = tracked(`${options.apiUrl}${path}${queryString(params)}`, init, signal);
    const clear = endingSession ? deadline(call.controller) : undefined;
    const timedOut = () =>
      endingSession &&
      call.controller.signal.reason instanceof DOMException &&
      call.controller.signal.reason.name === "TimeoutError";
    const noAnswer = () => new ApiError(0, "network_error", translate().t("api.noAnswer"));
    try {
      response = await call.pending;
    } catch (error) {
      clear?.();
      if (timedOut()) throw noAnswer();
      // Let TanStack Query recognise its own cancellations.
      if (signal?.aborted) throw error;
      // Aborted by endSession(): neither a network failure nor worth a retry.
      if (call.aborted())
        throw new ApiError(0, "session_ending", translate().t("api.sessionEnding"));
      throw new ApiError(0, "network_error", translate().t("api.unreachable"));
    }
    let payload: unknown;
    try {
      if (response.status === 204) return undefined as T;
      try {
        payload = await response.json();
      } catch {
        if (timedOut()) throw noAnswer(); // the body stalled past the deadline
        payload = null;
      }
    } finally {
      clear?.();
    }
    if (response.ok) return payload as T;
    if (isErrorBody(payload)) {
      const { code, message, details } = payload.error;
      const retryAfter = parseRetryAfter(response.headers.get("retry-after"));
      const error = new ApiError(response.status, code, message, details, retryAfter);
      if (response.status === 401 && code === "not_authenticated") {
        const reauthenticate = options.reauthenticate;
        if (method !== "GET" && !retried && !SESSION_PATHS.has(path) && reauthenticate) {
          // The sign-in passes the gate even while a session-ending write (a
          // password change) holds it, or while another one is queued.
          reauthing += 1;
          let outcome: ReauthOutcome;
          try {
            outcome = await reauthenticate();
          } finally {
            reauthing -= 1;
          }
          // The new sign-in set a new CSRF cookie: the retry reads it.
          if (outcome === "retry") {
            if (endingSession) await drain(); // what started meanwhile must not race it
            return request<T>(method, path, body, getOptions, true, endingSession);
          }
          if (outcome === "discard") throw error;
        }
        options.onUnauthorized?.();
      }
      throw error;
    }
    throw new ApiError(response.status, "internal_error", translate().t("api.unexpected"));
  }

  /** One upload request; `retried` after an in-place sign-in, like `request()`. */
  function sendUpload<T>(
    path: string,
    file: Blob,
    name: string,
    opts: UploadOptions,
    retried: boolean,
  ): Promise<T> {
    if (closing > 0) {
      return Promise.reject(new ApiError(0, "session_ending", translate().t("api.sessionEnding")));
    }
    const { signal, onProgress } = opts;
    if (signal?.aborted === true) {
      return Promise.reject(new DOMException(translate().t("api.uploadCancelled"), "AbortError"));
    }
    const controller = new AbortController();
    const follow = () => {
      controller.abort(signal?.reason);
    };
    signal?.addEventListener("abort", follow, { once: true });
    const xhr = (options.createXhr ?? (() => new XMLHttpRequest()))();
    const pending = new Promise<T>((resolve, reject) => {
      xhr.open("POST", `${options.apiUrl}${path}`);
      xhr.setRequestHeader("accept", "application/json");
      const locale = options.locale?.();
      if (locale !== undefined) xhr.setRequestHeader("accept-language", locale);
      xhr.setRequestHeader("content-type", "application/octet-stream");
      xhr.setRequestHeader(FILENAME_HEADER, encodeURIComponent(name));
      const token = readCookie(CSRF_COOKIE);
      if (token !== undefined) xhr.setRequestHeader(CSRF_HEADER, token);
      xhr.upload.onprogress = (event) => {
        onProgress?.(event.loaded, event.lengthComputable ? event.total : file.size);
      };
      xhr.onload = () => {
        let payload: unknown;
        try {
          payload = JSON.parse(xhr.responseText) as unknown;
        } catch {
          payload = null;
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(payload as T);
          return;
        }
        if (!isErrorBody(payload)) {
          reject(new ApiError(xhr.status, "internal_error", translate().t("api.unexpected")));
          return;
        }
        const { code, message, details } = payload.error;
        const retryAfter = parseRetryAfter(xhr.getResponseHeader("retry-after"));
        reject(new ApiError(xhr.status, code, message, details, retryAfter));
      };
      xhr.onerror = () => {
        reject(new ApiError(0, "network_error", translate().t("api.unreachable")));
      };
      xhr.onabort = () => {
        reject(
          signal?.aborted === true
            ? new DOMException(translate().t("api.uploadCancelled"), "AbortError")
            : new ApiError(0, "session_ending", translate().t("api.sessionEnding")),
        );
      };
      controller.signal.addEventListener("abort", () => {
        xhr.abort();
      });
      xhr.send(file);
    });
    const settled = pending.then(
      () => undefined,
      () => undefined,
    );
    inFlight.set(controller, settled);
    void settled.then(() => {
      inFlight.delete(controller);
      signal?.removeEventListener("abort", follow);
    });
    return pending.catch(async (error: unknown) => {
      if (!(error instanceof ApiError && error.status === 401)) throw error;
      if (error.code !== "not_authenticated") throw error;
      // Like any other write: sign in again in place, so the form is kept.
      const reauthenticate = options.reauthenticate;
      if (!retried && reauthenticate) {
        reauthing += 1;
        let outcome: ReauthOutcome;
        try {
          outcome = await reauthenticate();
        } finally {
          reauthing -= 1;
        }
        if (outcome === "retry") return sendUpload<T>(path, file, name, opts, true);
        if (outcome === "discard") throw error;
      }
      options.onUnauthorized?.();
      throw error;
    });
  }

  function upload<T>(path: string, file: Blob, name: string, opts: UploadOptions = {}): Promise<T> {
    return sendUpload<T>(path, file, name, opts, false);
  }

  return {
    upload,
    get: (path, getOptions) => request("GET", path, undefined, getOptions),
    post: (path, body) => request("POST", path, body),
    patch: (path, body) => request("PATCH", path, body),
    delete: (path) => request("DELETE", path),
    endSession: <T>(path: string, body?: unknown): Promise<T> => {
      closing += 1;
      const run = ending.then(async () => {
        try {
          await drain();
          return await request<T>("POST", path, body, {}, false, true);
        } finally {
          closing -= 1;
        }
      });
      ending = run.catch(() => undefined);
      return run;
    },
  };
}
