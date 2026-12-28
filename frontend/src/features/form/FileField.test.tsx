import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";

import { ApiError, type ApiClient, type UploadOptions } from "@/api/client";
import type { FieldMeta, JsonValue, Row } from "@/api/contract.gen";
import { ApiProvider } from "@/api/provider";
import { DEV_CONFIG } from "@/lib/config";
import { hasUnsavedChanges } from "@/lib/unsaved";
import { ConfigProvider } from "@/lib/ConfigProvider";
import { testField, testModel } from "@/test/fixtures";
import { fakeClient, renderRoutes } from "@/test/render";

import type { FileValue } from "./codec";
import { FileField } from "./FileField";
import { RecordForm } from "./RecordForm";

const photo = testField({
  name: "photo",
  label: "Photo",
  type: "image",
  nullable: true,
  upload: { max_bytes: 1024, accept: null },
});
const manual = testField({
  name: "manual",
  label: "Manual",
  type: "file",
  upload: { max_bytes: 4096, accept: ["application/pdf"] },
});

type Upload = ApiClient["upload"];

function Harness({
  field,
  initial,
  creating = false,
  disabled = false,
  allowEmpty = true,
  upload,
}: {
  field: FieldMeta;
  initial: FileValue;
  /** No record yet (create): nothing to link. */
  creating?: boolean;
  disabled?: boolean;
  allowEmpty?: boolean;
  upload: Upload;
}) {
  const [value, setValue] = useState(initial);
  const [busy, setBusy] = useState(false);
  return (
    <ConfigProvider value={DEV_CONFIG}>
      <ApiProvider client={fakeClient({ upload })}>
        <label htmlFor={`file-${field.name}`}>{field.label}</label>
        <FileField
          id={`file-${field.name}`}
          field={field}
          identity="products"
          pk={creating ? undefined : "7"}
          value={value}
          disabled={disabled}
          allowEmpty={allowEmpty}
          invalid={false}
          describedBy={undefined}
          onChange={setValue}
          onBusy={setBusy}
          inputRef={() => undefined}
        />
        <output data-testid="value">{JSON.stringify(value)}</output>
        <output data-testid="busy">{String(busy)}</output>
      </ApiProvider>
    </ConfigProvider>
  );
}

const png = (size = 10) => new File([new Uint8Array(size)], "photo.png", { type: "image/png" });

/** An upload the test settles, reporting its progress meanwhile. */
function controlledUpload() {
  let settle: { resolve: (v: unknown) => void; reject: (e: unknown) => void } | undefined;
  let options: UploadOptions | undefined;
  const upload = vi.fn((_path: string, _file: Blob, _name: string, opts?: UploadOptions) => {
    options = opts;
    return new Promise((resolve, reject) => {
      settle = { resolve, reject };
      opts?.signal?.addEventListener("abort", () => {
        reject(new DOMException("cancelled", "AbortError"));
      });
    });
  });
  return {
    upload: upload as unknown as Upload,
    calls: upload.mock.calls,
    progress: (loaded: number, total: number) => options?.onProgress?.(loaded, total),
    resolve: (value: unknown) => settle?.resolve(value),
    reject: (error: unknown) => settle?.reject(error),
  };
}

describe("FileField", () => {
  it("links the stored file and previews images inline", () => {
    render(<Harness field={photo} initial={{ name: "cat.png", token: null }} upload={vi.fn()} />);
    const link = screen.getByRole("link", { name: "cat.png" });
    expect(link).toHaveAttribute("href", "/admin/api/v1/models/products/items/7/files/photo");
    expect(link).toHaveAttribute("download");
    expect(screen.getByRole("img", { name: "Photo: cat.png" })).toHaveAttribute(
      "src",
      "/admin/api/v1/models/products/items/7/files/photo?inline=1",
    );
    expect(screen.getByLabelText("Photo")).toHaveAttribute(
      "accept",
      "image/png,image/jpeg,image/gif,image/webp",
    );
  });

  it("uses the field's accepted types and never previews files", () => {
    render(
      <Harness field={manual} initial={{ name: "guide.pdf", token: null }} upload={vi.fn()} />,
    );
    expect(screen.getByLabelText("Manual")).toHaveAttribute("accept", "application/pdf");
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.getByText("Up to 4 KB.")).toBeInTheDocument();
  });

  it("uploads a chosen file with progress, then holds its token", async () => {
    const user = userEvent.setup();
    const control = controlledUpload();
    render(<Harness field={photo} initial={{ name: null, token: null }} upload={control.upload} />);
    expect(screen.getByText("No file")).toBeInTheDocument();
    await user.upload(screen.getByLabelText("Photo"), png());
    expect(control.calls[0]?.[0]).toBe("/models/products/fields/photo/upload");
    expect(control.calls[0]?.[2]).toBe("photo.png");
    expect(screen.getByTestId("busy")).toHaveTextContent("true");
    act(() => {
      control.progress(5, 10);
    });
    expect(screen.getByRole("progressbar", { name: "Uploading photo.png" })).toHaveAttribute(
      "value",
      "5",
    );
    expect(screen.getByText("50%")).toBeInTheDocument();
    await act(async () => {
      control.resolve({ name: "photo.png", token: "tok" });
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.getByTestId("value")).toHaveTextContent('{"name":"photo.png","token":"tok"}');
    });
    expect(screen.getByTestId("busy")).toHaveTextContent("false");
    expect(screen.getByText("New file, saved with the form.")).toBeInTheDocument();
    // A new upload is not stored yet: no link, no preview.
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });

  it("refuses a file over the limit without uploading it", async () => {
    const user = userEvent.setup();
    const upload = vi.fn();
    render(<Harness field={photo} initial={{ name: null, token: null }} upload={upload} />);
    await user.upload(screen.getByLabelText("Photo"), png(2048));
    expect(screen.getByRole("alert")).toHaveTextContent("The file must be at most 1 KB.");
    expect(upload).not.toHaveBeenCalled();
  });

  it("shows the server's refusal and keeps the stored file", async () => {
    const user = userEvent.setup();
    const upload = vi
      .fn()
      .mockRejectedValue(
        new ApiError(422, "validation_error", "Upload a PNG, JPEG, GIF or WebP image."),
      );
    render(<Harness field={photo} initial={{ name: "cat.png", token: null }} upload={upload} />);
    await user.upload(screen.getByLabelText("Photo"), png());
    expect(await screen.findByRole("alert")).toHaveTextContent("Upload a PNG, JPEG");
    expect(screen.getByTestId("value")).toHaveTextContent('{"name":"cat.png","token":null}');
  });

  it("says when an upload fails for another reason", async () => {
    const user = userEvent.setup();
    const upload = vi.fn().mockRejectedValue(new Error("boom"));
    render(<Harness field={photo} initial={{ name: null, token: null }} upload={upload} />);
    await user.upload(screen.getByLabelText("Photo"), png());
    expect(await screen.findByRole("alert")).toHaveTextContent("The upload failed. Try again.");
  });

  it("can be cancelled", async () => {
    const user = userEvent.setup();
    const control = controlledUpload();
    render(<Harness field={photo} initial={{ name: null, token: null }} upload={control.upload} />);
    await user.upload(screen.getByLabelText("Photo"), png());
    await user.click(screen.getByRole("button", { name: "Cancel upload" }));
    await waitFor(() => {
      expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByTestId("value")).toHaveTextContent('{"name":null,"token":null}');
  });

  it("tries again while another upload of the admin's is running (429)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
      const upload = vi
        .fn()
        .mockRejectedValueOnce(new ApiError(429, "rate_limited", "Busy."))
        .mockResolvedValueOnce({ name: "photo.png", token: "tok" });
      render(<Harness field={photo} initial={{ name: null, token: null }} upload={upload} />);
      await user.upload(screen.getByLabelText("Photo"), png());
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1500);
      });
      await waitFor(() => {
        expect(screen.getByTestId("value")).toHaveTextContent('"token":"tok"');
      });
      expect(upload).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps trying while another upload holds the slot, until cancelled", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
      const upload = vi.fn().mockRejectedValue(new ApiError(429, "rate_limited", "Busy."));
      render(<Harness field={photo} initial={{ name: null, token: null }} upload={upload} />);
      await user.upload(screen.getByLabelText("Photo"), png());
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(upload.mock.calls.length).toBeGreaterThan(6); // past the old limit of five
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Cancel upload" }));
      await waitFor(() => {
        expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
      });
      const calls = upload.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(upload).toHaveBeenCalledTimes(calls);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops and shows the message when the write rate limit is spent (429 + Retry-After)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
      const upload = vi
        .fn()
        .mockRejectedValue(new ApiError(429, "rate_limited", "Too many requests.", null, 30));
      render(<Harness field={photo} initial={{ name: null, token: null }} upload={upload} />);
      await user.upload(screen.getByLabelText("Photo"), png());
      expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests.");
      expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Cancel upload" })).not.toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(upload).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("value")).toHaveTextContent('{"name":null,"token":null}');
      // The admin may choose the file again once the budget is back.
      upload.mockResolvedValueOnce({ name: "photo.png", token: "tok" });
      await user.upload(screen.getByLabelText("Photo"), png());
      await waitFor(() => {
        expect(screen.getByTestId("value")).toHaveTextContent('"token":"tok"');
      });
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not retry a 429 that is not the slot-busy answer", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
      // A proxy's own 429 (no contract body) is not the admin's upload slot.
      const upload = vi
        .fn()
        .mockRejectedValue(new ApiError(429, "internal_error", "Unexpected answer."));
      render(<Harness field={photo} initial={{ name: null, token: null }} upload={upload} />);
      await user.upload(screen.getByLabelText("Photo"), png());
      expect(await screen.findByRole("alert")).toHaveTextContent("Unexpected answer.");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(upload).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the message and does not retry when the limiter is down (503)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
      const upload = vi
        .fn()
        .mockRejectedValue(
          new ApiError(503, "service_unavailable", "A required service is unavailable."),
        );
      render(<Harness field={photo} initial={{ name: null, token: null }} upload={upload} />);
      await user.upload(screen.getByLabelText("Photo"), png());
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "A required service is unavailable.",
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(upload).toHaveBeenCalledTimes(1);
      expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the server's message and does not retry when the storage is full (507)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
      const upload = vi
        .fn()
        .mockRejectedValue(new ApiError(507, "storage_full", "Хранилище файлов заполнено."));
      render(<Harness field={photo} initial={{ name: null, token: null }} upload={upload} />);
      await user.upload(screen.getByLabelText("Photo"), png());
      // The server's localized text, not a generic "unavailable" or "failed" one.
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("Хранилище файлов заполнено.");
      expect(alert).not.toHaveTextContent(/unavailable/i);
      expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Cancel upload" })).not.toBeInTheDocument();
      // Not the busy-slot answer: never tried again on its own.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(upload).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("value")).toHaveTextContent('{"name":null,"token":null}');
      expect(screen.getByTestId("busy")).toHaveTextContent("false");
      // The admin may choose a file again once space is freed.
      upload.mockResolvedValueOnce({ name: "photo.png", token: "tok" });
      await user.upload(screen.getByLabelText("Photo"), png());
      await waitFor(() => {
        expect(screen.getByTestId("value")).toHaveTextContent('"token":"tok"');
      });
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancels its upload when it goes away", async () => {
    const user = userEvent.setup();
    const control = controlledUpload();
    const { unmount } = render(
      <Harness field={photo} initial={{ name: null, token: null }} upload={control.upload} />,
    );
    await user.upload(screen.getByLabelText("Photo"), png());
    const signal = control.calls[0]?.[3]?.signal;
    expect(signal?.aborted).toBe(false);
    unmount();
    expect(signal?.aborted).toBe(true);
  });

  it("uploads one file at a time across fields", async () => {
    const user = userEvent.setup();
    const settles: ((value: unknown) => void)[] = [];
    const upload = vi.fn(
      () =>
        new Promise((resolve) => {
          settles.push(resolve);
        }),
    );
    render(
      <>
        <Harness
          field={photo}
          initial={{ name: null, token: null }}
          upload={upload as unknown as Upload}
        />
        <Harness
          field={manual}
          initial={{ name: null, token: null }}
          upload={upload as unknown as Upload}
        />
      </>,
    );
    await user.upload(screen.getByLabelText("Photo"), png());
    const pdf = new File(["%PDF-"], "guide.pdf", { type: "application/pdf" });
    await user.upload(screen.getByLabelText("Manual"), pdf);
    expect(upload).toHaveBeenCalledTimes(1); // the second waits for the first
    await act(async () => {
      settles[0]?.({ name: "photo.png", token: "t1" });
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(upload).toHaveBeenCalledTimes(2);
    });
    await act(async () => {
      settles[1]?.({ name: "guide.pdf", token: "t2" });
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.getAllByText("New file, saved with the form.")).toHaveLength(2);
    });
  });

  it("removes the file", async () => {
    const user = userEvent.setup();
    render(<Harness field={photo} initial={{ name: "cat.png", token: null }} upload={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(screen.getByTestId("value")).toHaveTextContent('{"name":null,"token":null}');
    expect(screen.getByText("No file")).toBeInTheDocument();
  });

  it("offers no removal when the field cannot be empty", () => {
    render(
      <Harness
        field={manual}
        initial={{ name: "guide.pdf", token: null }}
        allowEmpty={false}
        upload={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
  });

  it("shows only the name and download when read-only", () => {
    render(
      <Harness
        field={photo}
        initial={{ name: "cat.png", token: null }}
        disabled
        upload={vi.fn()}
      />,
    );
    expect(screen.getByRole("link", { name: "cat.png" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Photo")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("names the file without a link on create (no record yet)", () => {
    render(
      <Harness
        field={photo}
        initial={{ name: "cat.png", token: null }}
        creating
        upload={vi.fn()}
      />,
    );
    expect(screen.getByText("cat.png")).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});

describe("RecordForm with file fields", () => {
  const model = testModel({
    identity: "products",
    fields: [testField({ name: "name", label: "Name" }), photo],
  });
  const row: Row = {
    pk: "7",
    data: { name: "Widget", photo: { name: "cat.png" } },
    labels: {},
    many_labels: {},
    truncated: [],
  };

  function setup(upload: Upload) {
    const onSubmit = vi.fn((body: Record<string, JsonValue>) =>
      Promise.resolve<Row>({ ...row, data: { ...row.data, ...body } }),
    );
    renderRoutes(
      [
        {
          path: "/",
          element: (
            <RecordForm
              model={model}
              mode="edit"
              row={row}
              submitLabel="Save"
              onSubmit={onSubmit}
              onSaved={() => undefined}
            />
          ),
        },
      ],
      { client: fakeClient({ upload }) },
    );
    return onSubmit;
  }

  it("cannot be saved while an upload runs, then sends the token", async () => {
    const user = userEvent.setup();
    const control = controlledUpload();
    const onSubmit = setup(control.upload);
    await user.upload(screen.getByLabelText("Photo"), png());
    expect(screen.getByRole("button", { name: "Uploading…" })).toBeDisabled();
    await act(async () => {
      control.resolve({ name: "photo.png", token: "tok" });
      await Promise.resolve();
    });
    const save = await screen.findByRole("button", { name: "Save" });
    expect(save).toBeEnabled();
    await user.click(save);
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith({ photo: "tok" });
    });
  });

  it("counts a running upload as an unsaved change", async () => {
    const user = userEvent.setup();
    const control = controlledUpload();
    setup(control.upload);
    expect(hasUnsavedChanges()).toBe(false);
    await user.upload(screen.getByLabelText("Photo"), png());
    await waitFor(() => {
      expect(hasUnsavedChanges()).toBe(true);
    });
    await act(async () => {
      control.reject(new DOMException("cancelled", "AbortError"));
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(hasUnsavedChanges()).toBe(false);
    });
  });

  it("sends null when the file is removed", async () => {
    const user = userEvent.setup();
    const onSubmit = setup(vi.fn());
    await user.click(screen.getByRole("button", { name: "Remove" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith({ photo: null });
    });
  });
});
