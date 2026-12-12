import { useEffect, useRef, useState } from "react";

import { ApiError } from "@/api/client";
import { useApi } from "@/api/context";
import type { FieldMeta, UploadResponse } from "@/api/contract.gen";
import { Button } from "@/components/ui/button";
import { useConfig } from "@/lib/config-context";

import type { FileValue } from "./codec";
import { fileUrl, formatBytes } from "./files";

/** The raster types FastStudio accepts for image fields (ADR-0023 §3). */
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
/** How often an upload refused with `429` (another tab's upload) is tried again. */
const BUSY_RETRIES = 5;
const BUSY_DELAY_MS = 1000;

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

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(new DOMException("The upload was cancelled.", "AbortError"));
      },
      { once: true },
    );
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
  const [progress, setProgress] = useState<Progress | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // Bumped after each upload so a replaced image's preview is fetched again.
  const [version, setVersion] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const input = useRef<HTMLInputElement | null>(null);
  const upload = field.upload;
  const image = field.type === "image";

  useEffect(() => {
    onBusy?.(progress !== null);
  }, [progress, onBusy]);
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
      setProblem(`The file must be at most ${formatBytes(upload.max_bytes)}.`);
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
            // Another tab's upload holds the admin's slot: try again shortly.
            const busy = error instanceof ApiError && error.status === 429;
            if (!busy || attempt >= BUSY_RETRIES) throw error;
            await wait(BUSY_DELAY_MS * (attempt + 1), abort.signal);
          }
        }
      });
      onChange({ name: response.name, token: response.token });
      setVersion((current) => current + 1);
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      setProblem(error instanceof ApiError ? error.message : "The upload failed. Try again.");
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
          <span className="text-muted-foreground">No file</span>
        ) : href !== null ? (
          <a
            href={href}
            download
            className="text-primary underline-offset-4 hover:underline"
            title={`Download ${value.name}`}
          >
            {value.name}
          </a>
        ) : (
          <span>{value.name}</span>
        )}
        {value.token !== null && (
          <span className="text-xs text-muted-foreground">New file, saved with the form.</span>
        )}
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
            aria-describedby={props.describedBy}
            className="max-w-xs text-sm file:mr-3 file:rounded-md file:border file:border-border file:bg-background file:px-3 file:py-1 file:text-sm"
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
              Remove
            </Button>
          )}
        </div>
      )}
      {progress !== null && (
        <div className="flex items-center gap-2 text-sm">
          <progress
            value={progress.loaded}
            max={Math.max(progress.total, 1)}
            aria-label={`Uploading ${progress.name}`}
            className="h-2 w-48"
          />
          <span aria-live="polite">{`${String(percent)}%`}</span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              controller.current?.abort();
            }}
          >
            Cancel upload
          </Button>
        </div>
      )}
      {upload !== null && upload !== undefined && !disabled && (
        <p className="text-xs text-muted-foreground">{`Up to ${formatBytes(upload.max_bytes)}.`}</p>
      )}
      {problem !== null && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
    </div>
  );
}
