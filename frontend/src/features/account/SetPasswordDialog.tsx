import { useEffect, useRef, useState, type FormEvent } from "react";

import { ApiError } from "@/api/client";
import { useSetPassword } from "@/api/hooks";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { useI18n } from "@/i18n/locale";
import { toast } from "@/lib/toast";

import { fieldErrors, firstInvalid, type FieldErrors } from "./fieldErrors";

const FIELDS = ["new_password", "confirm"] as const;
import { PasswordField } from "./PasswordFields";

/** "Set password" for another account (needs every permission; ADR-0013). */
export function SetPasswordButton({
  identity,
  pk,
  title,
}: {
  identity: string;
  pk: string;
  title: string;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const setPassword = useSetPassword(identity, pk);
  const inputs = useRef<Record<string, HTMLInputElement | null>>({});

  useEffect(() => {
    const name = firstInvalid(errors, FIELDS);
    if (name !== undefined) inputs.current[name]?.focus();
  }, [errors]);

  const close = () => {
    // Never keep typed passwords around once the dialog is gone.
    setOpen(false);
    setNext("");
    setConfirm("");
    setErrors({});
  };

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (next !== confirm) {
      setErrors({ confirm: t("account.passwordsDiffer") });
      return;
    }
    setErrors({});
    setPassword.mutate(
      { new_password: next },
      {
        onSuccess: () => {
          close();
          toast.success(t("account.passwordSet", { title }));
        },
        onError: (error) => {
          if (error instanceof ApiError && error.code === "validation_error") {
            setErrors(fieldErrors(error.details, FIELDS));
          } else {
            setErrors({
              form: error instanceof ApiError ? error.message : t("account.setFailed"),
            });
          }
        },
      },
    );
  };

  return (
    <>
      <Button
        type="button"
        variant="outline"
        onClick={() => {
          setOpen(true);
        }}
      >
        {t("account.setPassword")}
      </Button>
      <ConfirmDialog
        open={open}
        title={t("account.setPasswordFor", { title })}
        description={
          <form noValidate onSubmit={submit} className="flex flex-col gap-3 text-foreground">
            {errors.form !== undefined && (
              <p role="alert" className="text-sm text-destructive">
                {errors.form}
              </p>
            )}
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
          </form>
        }
        confirmLabel={setPassword.isPending ? t("common.saving") : t("account.setPassword")}
        busy={setPassword.isPending}
        onConfirm={() => {
          submit();
        }}
        onCancel={close}
      />
    </>
  );
}
