import { useEffect, useRef, useState } from "react";

import { ApiError } from "@/api/client";
import { useApi } from "@/api/context";
import type { FieldMeta, UploadResponse } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";
import { translate, useI18n } from "@/i18n/locale";
import { useConfig } from "@/lib/config-context";

import type { FileValue } from "./codec";
import { fileUrl, formatBytes } from "./files";

/** The raster types FastStudio accepts for image fields (ADR-0023 §3). */
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
/**
 * An upload refused because another tab's upload holds the admin's slot
 * (`429 rate_limited` without `Retry-After`) is tried again until that
 * upload ends, waiting a little longer each time (at most
 * `BUSY_MAX_DELAY_MS`); "Cancel upload" stops it. A spent write rate limit
 * (the same code, with `Retry-After`, ADR-0031 §3) is not retried: its
 * message is shown and the admin may choose the file again later.
 */
const BUSY_DELAY_MS = 1000;
const BUSY_MAX_DELAY_MS = 5000;

export interface FileFieldProps {
  id: string;
  field: FieldMeta;
  /** The model the form belongs to. */
  identity: string;
  /** The record's key (edit): links the stored file. */
  pk: string | undefined;
  value: FileValue;
  disabled: boolean;
  /** Whether the file may be removed (nullable, or optional on create). */
  allowEmpty: boolean;
  invalid: boolean;
  describedBy: string | undefined;
  onChange: (value: FileValue) => void;
  /** Tells the form an upload is running (it is not saved meanwhile). */
  onBusy?: ((busy: boolean) => void) | undefined;
  inputRef: (element: HTMLElement | null) => void;
}

/**
 * One server upload per admin at a time (ADR-0023 §5): this tab's uploads
 * run one after the other, so several fields never refuse each other.
 */
let queue: Promise<unknown> = Promise.resolve();

function enqueue<T>(task: () => Promise<T>): Promise<T> {
  const run = queue.then(task, task);
  queue = run.catch(() => undefined);
  return run;
}

/** Whether `error` is the slot-busy answer (not a spent rate limit). */
function slotBusy(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 429 &&
    error.code === "rate_limited" &&
    error.retryAfter === null
  );
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const cancel = () => {
      clearTimeout(timer);
      reject(new DOMException(translate().t("api.uploadCancelled"), "AbortError"));
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", cancel);
      resolve();
    }, ms);
    signal.addEventListener("abort", cancel, { once: true });
  });
}

interface Progress {
  name: string;
  loaded: number;
  total: number;
}

/**
 * A file or image field: the stored file's name (a download link) and, for
 * images, a preview; choosing a file uploads it at once, with progress and
 * cancel; "Remove" clears the field. Nothing is saved until the form is.
 */
export function FileField(props: FileFieldProps) {
  const { id, field, identity, pk, value, disabled, onChange, onBusy } = props;
  const client = useApi();
  const { apiUrl } = useConfig();
  const i18n = useI18n();
  const { t } = i18n;
  const [progress, setProgress] = useState<Progress | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // Bumped after each upload so a replaced image's preview is fetched again.
  const [version, setVersion] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const input = useRef<HTMLInputElement | null>(null);
  const upload = field.upload;
  const image = field.type === "image";

  const running = progress !== null;
  useEffect(() => {
    onBusy?.(running);
  }, [running, onBusy]);
  useEffect(
    () => () => {
      onBusy?.(false); // a field that goes away no longer holds the form
    },
    [onBusy],
  );
  useEffect(
    () => () => {
      controller.current?.abort(); // leaving the form cancels its upload
    },
    [],
  );

  const stored = value.token === null && value.name !== null && pk !== undefined;
  const href = stored ? fileUrl(apiUrl, identity, pk, field.name) : null;
  const preview =
    stored && image
      ? `${fileUrl(apiUrl, identity, pk, field.name, true)}${version > 0 ? `&v=${String(version)}` : ""}`
      : null;

  const choose = async (file: File) => {
    setProblem(null);
    if (upload !== null && upload !== undefined && file.size > upload.max_bytes) {
      setProblem(t("form.file.tooLarge", { size: formatBytes(upload.max_bytes, i18n) }));
      return;
    }
    const abort = new AbortController();
    controller.current = abort;
    setProgress({ name: file.name, loaded: 0, total: file.size });
    const path = `/models/${encodeURIComponent(identity)}/fields/${encodeURIComponent(field.name)}/upload`;
    const send = () =>
      client.upload<UploadResponse>(path, file, file.name, {
        signal: abort.signal,
        onProgress: (loaded, total) => {
          setProgress({ name: file.name, loaded, total });
        },
      });
    try {
      const response = await enqueue(async () => {
        for (let attempt = 0; ; attempt += 1) {
          try {
            return await send();
          } catch (error) {
            // Another tab's upload holds the admin's slot: try again when it ends.
            if (!slotBusy(error)) throw error;
            await wait(Math.min(BUSY_DELAY_MS * (attempt + 1), BUSY_MAX_DELAY_MS), abort.signal);
          }
        }
      });
      onChange({ name: response.name, token: response.token });
      setVersion((current) => current + 1);
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      setProblem(error instanceof ApiError ? error.message : t("form.file.failed"));
    } finally {
      if (controller.current === abort) controller.current = null;
      setProgress(null);
      if (input.current !== null) input.current.value = ""; // the same file can be chosen again
    }
  };

  const percent =
    progress === null || progress.total === 0
      ? 0
      : Math.round((progress.loaded / progress.total) * 100);

  return (
    <div className="flex flex-col gap-2">
      {preview !== null && (
        <img
          src={preview}
          alt={`${field.label}: ${value.name ?? ""}`}
          className="max-h-40 max-w-xs self-start rounded-md border border-border object-contain"
        />
      )}
      <p className="flex flex-wrap items-center gap-2 text-sm">
        {value.name === null ? (
          <span className="text-muted-foreground">{t("form.file.none")}</span>
        ) : href !== null ? (
          <a
            href={href}
            download
            className="text-primary underline-offset-4 hover:underline"
            title={t("common.download", { name: value.name })}
          >
            {value.name}
          </a>
        ) : (
          <span>{value.name}</span>
        )}
        <span role="status" className="text-xs text-muted-foreground">
          {value.token !== null ? t("form.file.pending") : ""}
        </span>
      </p>
      {!disabled && (
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={(element) => {
              input.current = element;
              props.inputRef(element);
            }}
            id={id}
            type="file"
            accept={(upload?.accept ?? (image ? IMAGE_TYPES : [])).join(",") || undefined}
            disabled={progress !== null}
            aria-invalid={props.invalid}
            aria-required={field.required}
            aria-describedby={props.describedBy}
            className="max-w-xs text-sm file:mr-3 file:rounded-md file:border file:border-input file:bg-background file:px-3 file:py-1 file:text-sm"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file !== undefined) void choose(file);
            }}
          />
          {value.name !== null && props.allowEmpty && progress === null && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                setProblem(null);
                onChange({ name: null, token: null });
              }}
            >
              {t("common.remove")}
            </Button>
          )}
        </div>
      )}
      {progress !== null && (
        <div className="flex items-center gap-2 text-sm">
          <progress
            value={progress.loaded}
            max={Math.max(progress.total, 1)}
            aria-label={t("form.file.uploading", { name: progress.name })}
            className="h-2 w-48"
          />
          <span aria-hidden>{`${String(percent)}%`}</span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              controller.current?.abort();
            }}
          >
            {t("form.file.cancel")}
          </Button>
        </div>
      )}
      {upload !== null && upload !== undefined && !disabled && (
        <p className="text-xs text-muted-foreground">
          {t("form.file.limit", { size: formatBytes(upload.max_bytes, i18n) })}
        </p>
      )}
      {problem !== null && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
    </div>
  );
}
