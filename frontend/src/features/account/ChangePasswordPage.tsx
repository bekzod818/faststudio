import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";

import { ApiError } from "@/api/client";
import type { UserResponse } from "@/api/contract.gen";
import { useApi } from "@/api/context";
import { queryKeys, useChangePassword, useMeta } from "@/api/hooks";
import { PageHeading } from "@/app/PageHeading";
import { clearPasswordChanged, notePasswordChanged } from "@/app/session";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/i18n/locale";
import { toast } from "@/lib/toast";
import { NotFoundPage } from "@/pages/NotFoundPage";

import { fieldErrors, firstInvalid, type FieldErrors } from "./fieldErrors";
import { PasswordField } from "./PasswordFields";

const FIELDS = ["current_password", "new_password", "confirm"] as const;

/** Route element for `/account/password`: change one's own password. */
export function ChangePasswordPage() {
  const meta = useMeta();
  const { t } = useI18n();
  const change = useChangePassword();
  const navigate = useNavigate();
  const api = useApi();
  const queryClient = useQueryClient();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const inputs = useRef<Record<string, HTMLInputElement | null>>({});
  const alertRef = useRef<HTMLParagraphElement>(null);

  // Move keyboard and screen-reader users to the first problem.
  useEffect(() => {
    const name = firstInvalid(errors, FIELDS);
    if (name !== undefined) inputs.current[name]?.focus();
    else if (errors.form !== undefined) alertRef.current?.focus();
  }, [errors]);

  if (meta.isPending) return <p role="status">{t("common.loading")}</p>;
  if (meta.data?.capabilities.change_password !== true) return <NotFoundPage />;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (next !== confirm) {
      setErrors({ confirm: t("account.passwordsDiffer") });
      return;
    }
    setErrors({});
    change.mutate(
      { current_password: current, new_password: next },
      {
        onSuccess: () => {
          // A 204 renewed the session or ended it (ADR-0030 §2). Ask who is
          // signed in: a 401 runs the unauthorized handler first, which sends
          // the admin to sign in with a notice that the password was changed.
          const changed = () => {
            toast.success(t("account.passwordChanged"));
            void navigate("/", { replace: true });
          };
          notePasswordChanged();
          void api
            .get<UserResponse>("/auth/me")
            .then(
              (me) => {
                queryClient.setQueryData(queryKeys.me, me);
                changed();
              },
              (error: unknown) => {
                // The 401 handler has sent the admin to sign in with the notice.
                // (If the in-place sign-in dialog was already open, it handles
                // the 401 instead and the form stays; signing in there works.)
                if (error instanceof ApiError && error.code === "not_authenticated") return;
                changed(); // e.g. offline: the password was changed all the same
              },
            )
            .finally(clearPasswordChanged);
        },
        onError: (error) => {
          if (error instanceof ApiError && error.code === "validation_error") {
            setErrors(fieldErrors(error.details, FIELDS));
          } else if (error instanceof ApiError && error.code === "rate_limited") {
            setErrors({ form: t("account.tooManyAttempts") });
          } else if (error instanceof ApiError && error.code === "protected_account") {
            // ADR-0031 §2: the server's localized refusal says why.
            setErrors({ form: error.message });
          } else {
            setErrors({ form: t("account.changeFailed") });
          }
        },
      },
    );
  };

  return (
    <section className="flex max-w-md flex-col gap-4">
      <PageHeading>{t("account.changePassword")}</PageHeading>
      <form noValidate onSubmit={submit} className="flex flex-col gap-4">
        {errors.form !== undefined && (
          <p
            role="alert"
            className="rounded-md border border-destructive px-3 py-2 text-sm text-destructive"
          >
            {errors.form}
          </p>
        )}
        <PasswordField
          ref={(element) => {
            inputs.current.current_password = element;
          }}
          label={t("account.currentPassword")}
          autoComplete="current-password"
          autoFocus
          value={current}
          onChange={setCurrent}
          error={errors.current_password}
        />
        <PasswordField
          ref={(element) => {
            inputs.current.new_password = element;
          }}
          label={t("account.newPassword")}
          autoComplete="new-password"
          value={next}
          onChange={setNext}
          error={errors.new_password}
        />
        <PasswordField
          ref={(element) => {
            inputs.current.confirm = element;
          }}
          label={t("account.confirmPassword")}
          autoComplete="new-password"
          value={confirm}
          onChange={setConfirm}
          error={errors.confirm}
        />
        <div>
          <Button type="submit" disabled={change.isPending || current === "" || next === ""}>
            {change.isPending ? t("common.saving") : t("account.changePassword")}
          </Button>
        </div>
      </form>
    </section>
  );
}
