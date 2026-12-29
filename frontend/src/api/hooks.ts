import {
  type QueryClient,
  type QueryKey,
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useCallback } from "react";

import {
  LOGIN_PATH,
  LOGOUT_PATH,
  PASSWORD_PATH,
  SIGN_OUT_EVERYWHERE_PATH,
  type QueryParams,
} from "./client";

import type {
  ActionRequest,
  ActionResponse,
  ChangePasswordRequest,
  ChoicesResponse,
  JsonValue,
  LinkCountsResponse,
  ListResponse,
  LoginRequest,
  MetaResponse,
  Row,
  SetPasswordRequest,
  UserResponse,
  WidgetData,
} from "./contract.gen";
import { useApi } from "./context";

export const queryKeys = {
  me: ["me"] as const,
  meta: ["meta"] as const,
  list: (identity: string, params: QueryParams) => ["list", identity, params] as const,
  item: (identity: string, pk: string) => ["item", identity, pk] as const,
  choices: (identity: string, field: string, q: string) => ["choices", identity, field, q] as const,
  choicePages: (identity: string, field: string, q: string) =>
    ["choices", identity, field, q, "pages"] as const,
  choiceLabel: (identity: string, field: string, value: string) =>
    ["choices", identity, field, { value }] as const,
  links: (identity: string, pk: string) => ["links", identity, pk] as const,
  widget: (id: string) => ["dashboard", id] as const,
};

/** Options per page of the choices endpoint (docs/api-contract.md, "Choices"). */
export const CHOICES_PAGE_SIZE = 20;

/** Path of one record; the primary key is always URL-encoded. */
export function itemPath(identity: string, pk: string): string {
  return `${itemsPath(identity)}/${encodeURIComponent(pk)}`;
}

/** One record with every visible field. */
export function useItem(identity: string, pk: string) {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.item(identity, pk),
    queryFn: ({ signal }) => api.get<Row>(itemPath(identity, pk), { signal }),
  });
}

/**
 * After any write, lists and relation choices of every model may show stale
 * labels (a renamed team appears in the users list), so all are refreshed.
 */
function invalidateAfterWrite(
  queryClient: ReturnType<typeof useQueryClient>,
  /** Lists to mark stale without refetching (they would fail now). */
  stale?: (key: QueryKey) => boolean,
): void {
  if (stale === undefined) {
    void queryClient.invalidateQueries({ queryKey: ["list"] });
  } else {
    void queryClient.invalidateQueries({
      queryKey: ["list"],
      predicate: (q) => !stale(q.queryKey),
    });
    void queryClient.invalidateQueries({
      queryKey: ["list"],
      predicate: (q) => stale(q.queryKey),
      refetchType: "none",
    });
  }
  void queryClient.invalidateQueries({ queryKey: ["choices"] });
  // Marked stale only: refetching now could ask for a record that was just deleted.
  void queryClient.invalidateQueries({ queryKey: ["links"], refetchType: "none" });
}

export function useCreateItem(identity: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: Record<string, JsonValue>) => api.post<Row>(itemsPath(identity), body),
    onSuccess: (row) => {
      queryClient.setQueryData(queryKeys.item(identity, row.pk), row);
      invalidateAfterWrite(queryClient);
    },
  });
}

export function useUpdateItem(identity: string, pk: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: Record<string, JsonValue>) => api.patch<Row>(itemPath(identity, pk), body),
    onSuccess: (row) => {
      queryClient.setQueryData(queryKeys.item(identity, pk), row);
      invalidateAfterWrite(queryClient);
    },
  });
}

/**
 * Deletes a record. `forget()` drops it from the cache; call it only once the
 * record's page has unmounted: removing the cached record while its page is
 * still mounted would make the page refetch it (a 404). It is stable for one
 * record, so it can be an effect dependency.
 */
/** Whether a list query key is a related panel of the record `identity`/`pk`. */
function isChildList(key: QueryKey, identity: string, pk: string): boolean {
  const params = key[2];
  if (key[0] !== "list" || typeof params !== "object" || params === null) return false;
  const { related_to: related, parent } = params as QueryParams;
  return typeof related === "string" && related.startsWith(`${identity}.`) && parent === pk;
}

export function useDeleteItem(identity: string, pk: string) {
  const api = useApi();
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: () => api.delete(itemPath(identity, pk)),
    onSuccess: () => {
      // The record's related panels (ADR-0021) would ask for the children of
      // a missing parent (404): they are only marked stale.
      invalidateAfterWrite(queryClient, (key) => isChildList(key, identity, pk));
    },
  });
  const forget = useCallback(() => {
    void queryClient.cancelQueries({ queryKey: queryKeys.item(identity, pk) });
    queryClient.removeQueries({
      queryKey: ["list"],
      predicate: (q) => isChildList(q.queryKey, identity, pk),
    });
    queryClient.removeQueries({ queryKey: queryKeys.item(identity, pk) });
    queryClient.removeQueries({ queryKey: queryKeys.links(identity, pk) });
  }, [queryClient, identity, pk]);
  return { ...mutation, forget };
}

/** Path of a model action; identity and name are always URL-encoded. */
export function actionPath(identity: string, name: string): string {
  return `/models/${encodeURIComponent(identity)}/actions/${encodeURIComponent(name)}`;
}

/**
 * Runs an action on the given records (ADR-0015). Lists, choices and links
 * are refreshed as after any write; the records it ran on are refetched too
 * (an action may change or delete the record whose page is open).
 */
export function useRunAction<V extends { name: string; pks: ActionRequest["pks"] }>(
  identity: string,
  /** Hook-level callbacks: unlike `mutate()` ones they run even after an unmount. */
  handlers: {
    onSuccess?: (result: ActionResponse, variables: V) => void;
    onError?: (error: unknown, variables: V) => void;
  } = {},
) {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ name, pks }: V) =>
      api.post<ActionResponse>(actionPath(identity, name), { pks } satisfies ActionRequest),
    onSuccess: (result, variables) => {
      invalidateAfterWrite(queryClient);
      for (const pk of variables.pks)
        void queryClient.invalidateQueries({ queryKey: queryKeys.item(identity, pk) });
      handlers.onSuccess?.(result, variables);
    },
    onError: (error, variables) => {
      handlers.onError?.(error, variables);
    },
  });
}

/** Options for a foreign-key field (first page, 20 items, searchable). */
export function useChoices(identity: string, field: string, q: string, enabled: boolean) {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.choices(identity, field, q),
    queryFn: ({ signal }) =>
      api.get<ChoicesResponse>(choicesPath(identity, field), {
        params: { q: q === "" ? undefined : q },
        signal,
      }),
    enabled,
    staleTime: 30_000,
    placeholderData: keepPreviousData,
  });
}

/**
 * The label of one key of a relation filter (`?value=`, ADR-0032 §3), to
 * show a value restored from the URL. Undefined while loading, and when the
 * server answers `404` (missing, out of scope or hidden: the caller shows the
 * key itself, which the URL already holds).
 */
export function useChoiceLabel(identity: string, field: string, value: string, enabled: boolean) {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.choiceLabel(identity, field, value),
    queryFn: ({ signal }) =>
      api.get<ChoicesResponse>(choicesPath(identity, field), { params: { value }, signal }),
    enabled,
    staleTime: 30_000,
    // The one item is the answer for this key, whatever its spelling: the
    // server sends its canonical form (`7` for `007`).
    select: (data) => data.items[0]?.label,
  });
}

/** Remember a label the user just chose, so the lookup above needs no request. */
export function seedChoiceLabel(
  queryClient: QueryClient,
  identity: string,
  field: string,
  value: string,
  label: string,
): void {
  const data: ChoicesResponse = { items: [{ value, label }], total: 1 };
  queryClient.setQueryData(queryKeys.choiceLabel(identity, field, value), data);
}

function choicesPath(identity: string, field: string): string {
  return `/models/${encodeURIComponent(identity)}/fields/${encodeURIComponent(field)}/choices`;
}

/**
 * Options for a many-to-many field, page after page (`fetchNextPage`).
 * Stops at the last page the server serves (`lastPage`, the offset cap).
 */
export function useChoicePages(
  identity: string,
  field: string,
  q: string,
  enabled: boolean,
  lastPage: number,
) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: queryKeys.choicePages(identity, field, q),
    queryFn: ({ pageParam, signal }) =>
      api.get<ChoicesResponse>(choicesPath(identity, field), {
        params: { q: q === "" ? undefined : q, page: pageParam === 1 ? undefined : pageParam },
        signal,
      }),
    initialPageParam: 1,
    getNextPageParam: (last, pages, page) =>
      pages.length * CHOICES_PAGE_SIZE < last.total && page < lastPage ? page + 1 : undefined,
    enabled,
    staleTime: 30_000,
    placeholderData: keepPreviousData,
  });
}

/** Many-to-many links a delete of the record would remove, per field. */
export function useLinkCounts(identity: string, pk: string, enabled: boolean) {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.links(identity, pk),
    queryFn: ({ signal }) =>
      api.get<LinkCountsResponse>(`${itemPath(identity, pk)}/links`, { signal }),
    enabled,
    staleTime: 0,
  });
}

/** Path of a model's collection; the identity is always URL-encoded. */
export function itemsPath(identity: string): string {
  return `/models/${encodeURIComponent(identity)}/items`;
}

/** One page of records. The previous page stays visible while the next loads. */
export function useList(identity: string, params: QueryParams) {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.list(identity, params),
    queryFn: ({ signal }) => api.get<ListResponse>(itemsPath(identity), { params, signal }),
    placeholderData: keepPreviousData,
  });
}

/** The signed-in admin; fails with `not_authenticated` when there is no session. */
export function useMe() {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.me,
    queryFn: () => api.get<UserResponse>("/auth/me"),
    staleTime: 60_000,
  });
}

/**
 * One dashboard widget's data (ADR-0024 §7): one request per widget, so a
 * slow widget never holds the others. Always stale (`staleTime` 0), so a
 * write elsewhere shows the next time the dashboard mounts.
 */
export function useWidgetData(id: string) {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.widget(id),
    queryFn: ({ signal }) =>
      api.get<WidgetData>(`/dashboard/${encodeURIComponent(id)}`, { signal }),
  });
}

/** Registered models and their fields. */
export function useMeta() {
  const api = useApi();
  return useQuery({
    queryKey: queryKeys.meta,
    queryFn: () => api.get<MetaResponse>("/meta"),
    staleTime: 5 * 60_000,
  });
}

export function useLogin() {
  const api = useApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LoginRequest) => api.post<UserResponse>(LOGIN_PATH, body),
    onSuccess: (data) => {
      // Queries only: clearing the MutationCache would drop this mutation's own state.
      queryClient.removeQueries();
      queryClient.setQueryData(queryKeys.me, data);
    },
  });
}

/**
 * POST a request that ends or replaces the session: query retries are
 * cancelled first, then `ApiClient.endSession` drains and gates the rest.
 */
function useEndSession(): <T = undefined>(path: string, body?: unknown) => Promise<T> {
  const api = useApi();
  const queryClient = useQueryClient();
  return async (path, body) => {
    await queryClient.cancelQueries(); // also stops their retries
    return api.endSession(path, body);
  };
}

/** Change the signed-in admin's password (`POST /auth/password`, 204). */
export function useChangePassword() {
  const endSession = useEndSession();
  return useMutation({
    // A late response could otherwise replace the session it re-issues.
    mutationFn: (body: ChangePasswordRequest) => endSession(PASSWORD_PATH, body),
  });
}

/** Set another account's password (`POST .../items/{pk}/password`, 204). */
export function useSetPassword(identity: string, pk: string) {
  const api = useApi();
  return useMutation({
    mutationFn: (body: SetPasswordRequest) => api.post(`${itemPath(identity, pk)}/password`, body),
  });
}

/**
 * Ends the session. The caller navigates away and drops cached data with
 * {@link forgetSession} only once the signed-in layout has unmounted;
 * clearing while it is still mounted would make its queries refetch (and
 * 401).
 */
export function useLogout() {
  const endSession = useEndSession();
  return useMutation({
    // A response still in flight, or a retry, may carry a renewed session
    // cookie: it must never arrive after the logout and bring it back.
    mutationFn: () => endSession(LOGOUT_PATH),
  });
}

/** End every session of the signed-in admin (`POST /auth/sign-out-everywhere`, 204). */
export function useSignOutEverywhere() {
  const endSession = useEndSession();
  return useMutation({ mutationFn: () => endSession(SIGN_OUT_EVERYWHERE_PATH) });
}

/** Cancel and drop every cached query: nothing of the previous session may show. */
export function forgetSession(queryClient: QueryClient): void {
  void queryClient.cancelQueries();
  queryClient.removeQueries();
}

/**
 * Cancel and drop the queries no mounted page uses, except the signed-in
 * admin. After an account switch, the page that was leaving may have fetched
 * again before it unmounted; this runs once it is gone.
 */
export function forgetUnobserved(queryClient: QueryClient): void {
  const filters = {
    type: "inactive" as const,
    predicate: (query: { queryKey: readonly unknown[] }) => query.queryKey[0] !== queryKeys.me[0],
  };
  void queryClient.cancelQueries(filters);
  queryClient.removeQueries(filters);
}
