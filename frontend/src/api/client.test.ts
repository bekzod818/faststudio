import { ApiError, createApiClient, type ReauthOutcome } from "./client";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function call(mock: ReturnType<typeof vi.fn<typeof fetch>>): [string, RequestInit] {
  const first = mock.mock.calls[0];
  if (first === undefined) throw new Error("fetch was not called");
  const [input, init] = first;
  if (typeof input !== "string") throw new Error("expected a string URL");
  return [input, init ?? {}];
}

describe("api client", () => {
  const fetchMock = vi.fn<typeof fetch>();
  const onUnauthorized = vi.fn();
  const client = createApiClient({ apiUrl: "/admin/api/v1", fetch: fetchMock, onUnauthorized });

  beforeEach(() => {
    fetchMock.mockReset();
    onUnauthorized.mockReset();
    document.cookie = "faststudio_csrftoken=tok123; path=/";
  });

  it("sends GET requests without a CSRF header, with credentials", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(200, { ok: true }));
    await expect(client.get("/meta")).resolves.toEqual({ ok: true });
    const [url, init] = call(fetchMock);
    expect(url).toBe("/admin/api/v1/meta");
    expect(init.credentials).toBe("same-origin");
    expect(new Headers(init.headers).has("x-faststudio-csrf")).toBe(false);
  });

  it.each(["post", "patch", "delete"] as const)(
    "sends the CSRF token from the cookie on %s",
    async (method) => {
      fetchMock.mockResolvedValueOnce(jsonResponse(200, {}));
      await client[method]("/x", method === "delete" ? undefined : { a: 1 });
      const [, init] = call(fetchMock);
      const headers = new Headers(init.headers);
      expect(headers.get("x-faststudio-csrf")).toBe("tok123");
      if (method !== "delete") {
        expect(headers.get("content-type")).toBe("application/json");
        expect(init.body).toBe(JSON.stringify({ a: 1 }));
      }
    },
  );

  it("returns undefined for 204 responses", async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await expect(client.delete("/x")).resolves.toBeUndefined();
  });

  it("parses contract errors", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(422, {
        error: {
          code: "validation_error",
          message: "Invalid input.",
          details: [{ loc: ["title"], msg: "required", type: "missing" }],
        },
      }),
    );
    const error = await client.post("/x", {}).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 422,
      code: "validation_error",
      message: "Invalid input.",
      details: [{ loc: ["title"], msg: "required", type: "missing" }],
    });
  });

  it("exposes Retry-After (seconds) on rate-limit errors", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({ error: { code: "rate_limited", message: "Too many.", details: null } }),
        { status: 429, headers: { "content-type": "application/json", "retry-after": "7" } },
      ),
    );
    await expect(client.post("/x", {})).rejects.toMatchObject({
      status: 429,
      code: "rate_limited",
      message: "Too many.",
      retryAfter: 7,
    });
  });

  it.each([
    ["no header", undefined],
    ["an HTTP date", "Wed, 21 Oct 2026 07:28:00 GMT"],
    ["a negative number", "-3"],
    ["a fraction", "1.5"],
    ["garbage", "soon"],
    ["an empty value", ""],
  ])("leaves retryAfter null for %s", async (_label, value) => {
    const headers: Record<string, string> = { "content-type": "application/json" };
    if (value !== undefined) headers["retry-after"] = value;
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({ error: { code: "rate_limited", message: "Too many.", details: null } }),
        { status: 429, headers },
      ),
    );
    const error = await client.post("/x", {}).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).retryAfter).toBeNull();
  });

  it("maps non-contract failures to internal_error", async () => {
    fetchMock.mockResolvedValueOnce(new Response("<html>bad gateway</html>", { status: 502 }));
    await expect(client.get("/x")).rejects.toMatchObject({ status: 502, code: "internal_error" });
  });

  it("maps network failures to a network error", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(client.get("/x")).rejects.toMatchObject({ status: 0, code: "network_error" });
  });

  it("notifies on 401 not_authenticated", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(401, {
        error: { code: "not_authenticated", message: "Authentication required.", details: null },
      }),
    );
    await expect(client.get("/meta")).rejects.toMatchObject({ code: "not_authenticated" });
    expect(onUnauthorized).toHaveBeenCalledOnce();
  });

  it("does not treat a failed login as a session expiry", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(401, {
        error: { code: "invalid_credentials", message: "Invalid.", details: null },
      }),
    );
    await expect(client.post("/auth/login", {})).rejects.toMatchObject({
      code: "invalid_credentials",
    });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("encodes query params and skips undefined values", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response("{}", { status: 200 }));
    const api = createApiClient({ apiUrl: "/admin/api/v1", fetch: fetchMock });
    await api.get("/models/users/items", {
      params: { page: 2, q: "a&b=c", "filter[is_active]": "true", ordering: undefined },
    });
    const [url] = call(fetchMock);
    expect(url).toBe(
      "/admin/api/v1/models/users/items?page=2&q=a%26b%3Dc&filter%5Bis_active%5D=true",
    );
  });

  it("passes the abort signal and rethrows cancellations untouched", async () => {
    const controller = new AbortController();
    const abort = new DOMException("aborted", "AbortError");
    const fetchMock = vi.fn<typeof fetch>((_input, init) => {
      expect(init?.signal?.aborted).toBe(false);
      controller.abort();
      expect(init?.signal?.aborted).toBe(true); // the caller's signal is followed
      return Promise.reject(abort);
    });
    const api = createApiClient({ apiUrl: "/api", fetch: fetchMock });
    await expect(api.get("/x", { signal: controller.signal })).rejects.toBe(abort);
  });

  it("ends a session only after every request in flight settled (ADR-0013)", async () => {
    const events: string[] = [];
    let finishLogout: (response: Response) => void = () => undefined;
    const fetchMock = vi.fn<typeof fetch>((input, init) => {
      const url = input as string;
      events.push(`${init?.method ?? "GET"} ${url}`);
      if (url.endsWith("/auth/logout")) {
        return new Promise<Response>((resolve) => {
          finishLogout = resolve;
        });
      }
      if (url.endsWith("/later")) return Promise.resolve(jsonResponse(200, { ok: true }));
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          events.push(`aborted ${url}`);
          reject(new DOMException("aborted", "AbortError"));
        });
      });
    });
    const api = createApiClient({ apiUrl: "/api", fetch: fetchMock });
    const read = api.get("/models/a/items");
    const write = api.patch("/models/a/items/1", { x: 1 });
    const logout = api.endSession("/auth/logout");
    // Not a network failure (no error toast, no retry): the session is ending.
    await expect(read).rejects.toMatchObject({ code: "session_ending" });
    await expect(write).rejects.toMatchObject({ code: "session_ending" });
    await vi.waitFor(() => {
      expect(events).toContain("POST /api/auth/logout");
    });
    // While the logout is on its way nothing else is sent (no retry, no click).
    await expect(api.get("/models/a/items")).rejects.toMatchObject({ code: "session_ending" });
    finishLogout(new Response(null, { status: 204 }));
    await expect(logout).resolves.toBeUndefined();
    expect(events).toEqual([
      "GET /api/models/a/items",
      "PATCH /api/models/a/items/1",
      "aborted /api/models/a/items",
      "aborted /api/models/a/items/1",
      "POST /api/auth/logout",
    ]);
    await expect(api.get("/later")).resolves.toEqual({ ok: true }); // open again
  });

  it("lets the admin sign in again when a password change meets an ended session", async () => {
    const sent: string[] = [];
    let signedIn = false;
    const fetchMock = vi.fn<typeof fetch>((input, init) => {
      const url = input as string;
      sent.push(`${init?.method ?? "GET"} ${url}`);
      if (url.endsWith("/auth/login")) {
        signedIn = true;
        return Promise.resolve(jsonResponse(200, { user: { id: "1", username: "a" } }));
      }
      return Promise.resolve(
        signedIn
          ? new Response(null, { status: 204 })
          : jsonResponse(401, { error: { code: "not_authenticated", message: "Sign in." } }),
      );
    });
    const onUnauthorized = vi.fn();
    const api = createApiClient({
      apiUrl: "/api",
      fetch: fetchMock,
      onUnauthorized,
      // The dialog: signs in through the same client while the change waits.
      reauthenticate: async () => {
        await api.post("/auth/login", { username: "a", password: "p" });
        return "retry";
      },
    });
    await expect(api.endSession("/auth/password", { x: 1 })).resolves.toBeUndefined();
    expect(sent).toEqual([
      "POST /api/auth/password",
      "POST /api/auth/login",
      "POST /api/auth/password",
    ]);
    expect(onUnauthorized).not.toHaveBeenCalled();
    await expect(api.get("/later")).resolves.toBeUndefined(); // the gate is open again
  });

  it("lets the sign-in through when a sign-out is queued behind a password change", async () => {
    // M20 follow-up N1: the queued sign-out used to keep the gate closed, so
    // the dialog's sign-in could never be sent.
    const sent: string[] = [];
    let signedIn = false;
    const fetchMock = vi.fn<typeof fetch>((input, init) => {
      const url = input as string;
      sent.push(`${init?.method ?? "GET"} ${url}`);
      if (url.endsWith("/auth/login")) {
        signedIn = true;
        return Promise.resolve(jsonResponse(200, { user: { id: "1", username: "a" } }));
      }
      if (url.endsWith("/auth/logout")) return Promise.resolve(new Response(null, { status: 204 }));
      return Promise.resolve(
        signedIn
          ? new Response(null, { status: 204 })
          : jsonResponse(401, { error: { code: "not_authenticated", message: "Sign in." } }),
      );
    });
    let logout: Promise<unknown> = Promise.resolve();
    const api = createApiClient({
      apiUrl: "/api",
      fetch: fetchMock,
      reauthenticate: async () => {
        logout = api.endSession("/auth/logout"); // the admin clicked Sign out meanwhile
        await api.post("/auth/login", { username: "a", password: "p" });
        return "retry";
      },
    });
    await expect(api.endSession("/auth/password", { x: 1 })).resolves.toBeUndefined();
    await expect(logout).resolves.toBeUndefined();
    expect(sent).toEqual([
      "POST /api/auth/password",
      "POST /api/auth/login",
      "POST /api/auth/password",
      "POST /api/auth/logout",
    ]);
  });

  it("gives up a session-ending POST that never answers and reopens the gate", async () => {
    // M20 follow-up N2.
    const fetchMock = vi.fn<typeof fetch>(
      (input, init) =>
        new Promise<Response>((resolve, reject) => {
          if ((input as string).endsWith("/later")) {
            resolve(jsonResponse(200, { ok: true }));
            return;
          }
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("aborted", "AbortError"));
          });
        }),
    );
    const api = createApiClient({ apiUrl: "/api", fetch: fetchMock, sessionEndTimeoutMs: 20 });
    await expect(api.endSession("/auth/logout")).rejects.toMatchObject({
      code: "network_error",
      message: "The server did not answer; the change may or may not have been applied.",
    });
    await expect(api.get("/later")).resolves.toEqual({ ok: true }); // the gate is open again
  });

  it("keeps the gate closed for everything but the in-place sign-in", async () => {
    const sent: string[] = [];
    let finishLogout: (response: Response) => void = () => undefined;
    const fetchMock = vi.fn<typeof fetch>((input, init) => {
      const url = input as string;
      sent.push(`${init?.method ?? "GET"} ${url}`);
      return new Promise<Response>((resolve) => {
        finishLogout = resolve;
      });
    });
    const api = createApiClient({ apiUrl: "/api", fetch: fetchMock });
    const logout = api.endSession("/auth/logout");
    await vi.waitFor(() => {
      expect(sent).toEqual(["POST /api/auth/logout"]);
    });
    // A read, and a login from the login page (no in-place sign-in pending),
    // must not race the logout that is on its way.
    await expect(api.get("/meta")).rejects.toMatchObject({ code: "session_ending" });
    await expect(api.post("/auth/login", { username: "a", password: "p" })).rejects.toMatchObject({
      code: "session_ending",
    });
    finishLogout(new Response(null, { status: 204 }));
    await logout;
    expect(sent).toEqual(["POST /api/auth/logout"]);
  });

  it("gives up when the body of a session-ending answer stalls", async () => {
    const fetchMock = vi.fn<typeof fetch>((_input, init) =>
      Promise.resolve(
        new Response(
          new ReadableStream({
            start(stream) {
              init?.signal?.addEventListener("abort", () => {
                stream.error(new DOMException("aborted", "AbortError"));
              });
            },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
      ),
    );
    const api = createApiClient({ apiUrl: "/api", fetch: fetchMock, sessionEndTimeoutMs: 20 });
    await expect(api.endSession("/auth/password", { x: 1 })).rejects.toMatchObject({
      code: "network_error",
    });
  });

  it("queues a second endSession instead of aborting the first", async () => {
    const sent: string[] = [];
    let finishFirst: (response: Response) => void = () => undefined;
    const fetchMock = vi.fn<typeof fetch>((input, init) => {
      const url = input as string;
      sent.push(url);
      if (url.endsWith("/auth/password")) {
        init?.signal?.addEventListener("abort", () => sent.push("aborted password"));
        return new Promise<Response>((resolve) => {
          finishFirst = resolve;
        });
      }
      return Promise.resolve(new Response(null, { status: 204 }));
    });
    const api = createApiClient({ apiUrl: "/api", fetch: fetchMock });
    const change = api.endSession("/auth/password", { x: 1 });
    const logout = api.endSession("/auth/logout");
    await vi.waitFor(() => {
      expect(sent).toEqual(["/api/auth/password"]);
    });
    finishFirst(new Response(null, { status: 204 }));
    await expect(change).resolves.toBeUndefined();
    await expect(logout).resolves.toBeUndefined();
    expect(sent).toEqual(["/api/auth/password", "/api/auth/logout"]);
  });
});

/** A scripted XMLHttpRequest: the test answers, fails or watches aborts. */
class FakeXhr {
  method = "";
  url = "";
  headers: Record<string, string> = {};
  body: unknown = null;
  status = 0;
  responseText = "";
  responseHeaders: Record<string, string> = {};
  aborted = false;
  upload: { onprogress: ((event: ProgressEvent) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;

  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name.toLowerCase()] = value;
  }
  send(body: unknown) {
    this.body = body;
  }
  abort() {
    this.aborted = true;
    this.onabort?.();
  }
  progress(loaded: number, total: number, lengthComputable = true) {
    this.upload.onprogress?.({ loaded, total, lengthComputable } as ProgressEvent);
  }
  getResponseHeader(name: string): string | null {
    return this.responseHeaders[name.toLowerCase()] ?? null;
  }
  answer(status: number, body: unknown, headers: Record<string, string> = {}) {
    this.responseHeaders = headers;
    this.status = status;
    this.responseText = typeof body === "string" ? body : JSON.stringify(body);
    this.onload?.();
  }
}

describe("api client uploads", () => {
  const onUnauthorized = vi.fn();
  let xhrs: FakeXhr[] = [];
  const fetchMock = vi.fn<typeof fetch>();
  const client = createApiClient({
    apiUrl: "/admin/api/v1",
    fetch: fetchMock,
    onUnauthorized,
    createXhr: () => {
      const xhr = new FakeXhr();
      xhrs.push(xhr);
      return xhr as unknown as XMLHttpRequest;
    },
  });
  const file = new Blob(["0123456789"]);
  const last = () => {
    const xhr = xhrs.at(-1);
    if (xhr === undefined) throw new Error("no upload was sent");
    return xhr;
  };

  beforeEach(() => {
    xhrs = [];
    onUnauthorized.mockReset();
    fetchMock.mockReset();
    document.cookie = "faststudio_csrftoken=tok123; path=/";
  });

  it("sends the raw file with its encoded name and the CSRF token", async () => {
    const progress = vi.fn();
    const pending = client.upload("/models/p/fields/photo/upload", file, "Фото 1.png", {
      onProgress: progress,
    });
    const xhr = last();
    expect([xhr.method, xhr.url]).toEqual(["POST", "/admin/api/v1/models/p/fields/photo/upload"]);
    expect(xhr.headers["x-faststudio-filename"]).toBe(encodeURIComponent("Фото 1.png"));
    expect(xhr.headers["x-faststudio-csrf"]).toBe("tok123");
    expect(xhr.headers["content-type"]).toBe("application/octet-stream");
    expect(xhr.body).toBe(file);
    xhr.progress(5, 10);
    xhr.progress(7, 0, false); // no length: the file's size
    expect(progress.mock.calls).toEqual([
      [5, 10],
      [7, 10],
    ]);
    xhr.answer(201, { token: "t", name: "Foto_1.png" });
    await expect(pending).resolves.toEqual({ token: "t", name: "Foto_1.png" });
  });

  it("turns contract errors into ApiErrors", async () => {
    const pending = client.upload("/u", file, "a.png");
    last().answer(413, {
      error: { code: "payload_too_large", message: "Too big.", details: null },
    });
    await expect(pending).rejects.toMatchObject({ status: 413, code: "payload_too_large" });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("passes a full storage (507 storage_full) on with the server's message", async () => {
    const pending = client.upload("/u", file, "a.png");
    last().answer(507, {
      error: { code: "storage_full", message: "The file storage is full.", details: null },
    });
    await expect(pending).rejects.toMatchObject({
      status: 507,
      code: "storage_full",
      message: "The file storage is full.",
      retryAfter: null,
    });
    expect(onUnauthorized).not.toHaveBeenCalled();
    expect(xhrs).toHaveLength(1);
  });

  it("exposes Retry-After on a rate-limited upload, and null without one", async () => {
    const body = { error: { code: "rate_limited", message: "Too many.", details: null } };
    const limited = client.upload("/u", file, "a.txt");
    last().answer(429, body, { "retry-after": "12" });
    await expect(limited).rejects.toMatchObject({
      status: 429,
      code: "rate_limited",
      message: "Too many.",
      retryAfter: 12,
    });
    const busy = client.upload("/u", file, "a.txt");
    last().answer(429, body);
    await expect(busy).rejects.toMatchObject({ status: 429, retryAfter: null });
    const malformed = client.upload("/u", file, "a.txt");
    last().answer(429, body, { "retry-after": "later" });
    await expect(malformed).rejects.toMatchObject({ status: 429, retryAfter: null });
  });

  it("signs out on 401 when it cannot sign in again in place", async () => {
    const pending = client.upload("/u", file, "a.png");
    last().answer(401, {
      error: { code: "not_authenticated", message: "Sign in.", details: null },
    });
    await expect(pending).rejects.toMatchObject({ code: "not_authenticated" });
    expect(onUnauthorized).toHaveBeenCalledOnce();
    expect(xhrs).toHaveLength(1);
  });

  it("reports unexpected answers and network failures", async () => {
    const odd = client.upload("/u", file, "a.png");
    last().answer(502, "<html>");
    await expect(odd).rejects.toMatchObject({ code: "internal_error" });
    const failed = client.upload("/u", file, "a.png");
    last().onerror?.();
    await expect(failed).rejects.toMatchObject({ code: "network_error" });
  });

  it("is cancelled by its signal", async () => {
    const controller = new AbortController();
    const pending = client.upload("/u", file, "a.png", { signal: controller.signal });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(last().aborted).toBe(true);
    const early = client.upload("/u", file, "a.png", { signal: controller.signal });
    await expect(early).rejects.toMatchObject({ name: "AbortError" });
    expect(xhrs).toHaveLength(1); // an already cancelled upload is never sent
  });

  it("is aborted when the session ends, and refused meanwhile", async () => {
    const pending = client.upload("/u", file, "a.png");
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    const ending = client.endSession("/auth/logout");
    const refused = client.upload("/u", file, "b.png");
    await expect(pending).rejects.toMatchObject({ code: "session_ending" });
    await expect(refused).rejects.toMatchObject({ code: "session_ending" });
    await ending;
    expect(xhrs).toHaveLength(1);
  });
});

describe("api client uploads after the session expired", () => {
  const unauthorized = {
    error: { code: "not_authenticated", message: "Sign in.", details: null },
  };
  const file = new Blob(["x"]);

  function setup(outcome: ReauthOutcome) {
    const xhrs: FakeXhr[] = [];
    const onUnauthorized = vi.fn();
    const reauthenticate = vi.fn(() => Promise.resolve(outcome));
    const client = createApiClient({
      apiUrl: "/a",
      fetch: vi.fn<typeof fetch>(),
      onUnauthorized,
      reauthenticate,
      createXhr: () => {
        const xhr = new FakeXhr();
        xhrs.push(xhr);
        return xhr as unknown as XMLHttpRequest;
      },
    });
    return { client, xhrs, onUnauthorized, reauthenticate };
  }

  it("signs in again in place and sends the same file once more", async () => {
    const { client, xhrs, onUnauthorized, reauthenticate } = setup("retry");
    const pending = client.upload("/u", file, "a.png");
    xhrs[0]?.answer(401, unauthorized);
    await vi.waitFor(() => {
      expect(xhrs).toHaveLength(2);
    });
    expect(reauthenticate).toHaveBeenCalledOnce();
    expect(xhrs[1]?.body).toBe(file);
    xhrs[1]?.answer(201, { token: "t", name: "a.png" });
    await expect(pending).resolves.toEqual({ token: "t", name: "a.png" });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it("retries only once", async () => {
    const { client, xhrs, onUnauthorized } = setup("retry");
    const pending = client.upload("/u", file, "a.png");
    xhrs[0]?.answer(401, unauthorized);
    await vi.waitFor(() => {
      expect(xhrs).toHaveLength(2);
    });
    xhrs[1]?.answer(401, unauthorized);
    await expect(pending).rejects.toMatchObject({ code: "not_authenticated" });
    expect(onUnauthorized).toHaveBeenCalledOnce();
    expect(xhrs).toHaveLength(2);
  });

  it("fails quietly when another account signed in", async () => {
    const { client, xhrs, onUnauthorized } = setup("discard");
    const pending = client.upload("/u", file, "a.png");
    xhrs[0]?.answer(401, unauthorized);
    await expect(pending).rejects.toMatchObject({ code: "not_authenticated" });
    expect(onUnauthorized).not.toHaveBeenCalled();
    expect(xhrs).toHaveLength(1);
  });

  it("ends the session when the admin cancels the sign-in", async () => {
    const { client, xhrs, onUnauthorized } = setup("cancel");
    const pending = client.upload("/u", file, "a.png");
    xhrs[0]?.answer(401, unauthorized);
    await expect(pending).rejects.toMatchObject({ code: "not_authenticated" });
    expect(onUnauthorized).toHaveBeenCalledOnce();
  });

  it("never asks for a sign-in on other 401s", async () => {
    const { client, xhrs, reauthenticate } = setup("retry");
    const pending = client.upload("/u", file, "a.png");
    xhrs[0]?.answer(401, { error: { code: "invalid_credentials", message: "x", details: null } });
    await expect(pending).rejects.toMatchObject({ code: "invalid_credentials" });
    expect(reauthenticate).not.toHaveBeenCalled();
  });
});

describe("api client locale (ADR-0025 §2)", () => {
  const fetchMock = vi.fn<typeof fetch>();
  let locale = "ru";
  let xhr: FakeXhr | undefined;
  const client = createApiClient({
    apiUrl: "/admin/api/v1",
    fetch: fetchMock,
    locale: () => locale,
    createXhr: () => {
      xhr = new FakeXhr();
      return xhr as unknown as XMLHttpRequest;
    },
  });

  beforeEach(() => {
    fetchMock.mockReset();
    locale = "ru";
  });

  it("sends the chosen locale on every request, read per request", async () => {
    fetchMock.mockImplementation(() => Promise.resolve(jsonResponse(200, {})));
    await client.get("/meta");
    locale = "uz";
    await client.post("/x", { a: 1 });
    const sent = fetchMock.mock.calls.map(([, init]) =>
      new Headers(init?.headers).get("accept-language"),
    );
    expect(sent).toEqual(["ru", "uz"]);
  });

  it("sends it on uploads too", async () => {
    const pending = client.upload("/models/p/fields/photo/upload", new Blob(["x"]), "a.png");
    expect(xhr?.headers["accept-language"]).toBe("ru");
    xhr?.answer(201, { token: "t", name: "a.png" });
    await pending;
  });

  it("leaves the browser's header alone without a locale", async () => {
    const plain = createApiClient({ apiUrl: "/admin/api/v1", fetch: fetchMock });
    fetchMock.mockResolvedValueOnce(jsonResponse(200, {}));
    await plain.get("/meta");
    const [, init] = call(fetchMock);
    expect(new Headers(init.headers).has("accept-language")).toBe(false);
  });
});
