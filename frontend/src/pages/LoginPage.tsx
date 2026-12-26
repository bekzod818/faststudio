import "@/lib/zod-setup"; // first: before any zod schema parses

import { zodResolver } from "@hookform/resolvers/zod";
import { useEffect, useMemo, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { useQueryClient } from "@tanstack/react-query";
import { Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { z } from "zod";

import { ApiError } from "@/api/client";
import { queryKeys, useLogin } from "@/api/hooks";
import { usePageTitle } from "@/app/page";
import { Brand } from "@/app/theme/Brand";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { noticeFor, useI18n, useTitle } from "@/i18n/locale";
import { LocaleSwitcher } from "@/i18n/LocaleSwitcher";
import type { Translator } from "@/i18n/translate";
import { useConfig } from "@/lib/config-context";
import { safeNext } from "@/lib/navigation";
import { hasForbiddenCharacters } from "@/lib/text";

// Mirrors the backend's LoginRequest limits; the server stays authoritative.
function loginSchema({ t }: Translator) {
  return z.object({
    username: z
      .string()
      .min(1, t("login.enterUsername"))
      .max(150, t("login.usernameTooLong"))
      .refine((value) => !hasForbiddenCharacters(value), t("login.usernameInvalid")),
    password: z.string().min(1, t("login.enterPassword")).max(1024, t("login.passwordTooLong")),
  });
}
type LoginValues = z.infer<ReturnType<typeof loginSchema>>;

export function LoginPage() {
  const config = useConfig();
  const i18n = useI18n();
  const { t } = i18n;
  const title = useTitle(config);
  const notice = noticeFor(config, i18n.locale);
  usePageTitle(t("login.signIn"));
  const schema = useMemo(() => loginSchema(i18n), [i18n]);
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const login = useLogin();
  const [formError, setFormError] = useState<string | null>(null);
  const form = useForm<LoginValues>({
    resolver: zodResolver(schema),
    defaultValues: { username: "", password: "" },
  });
  const { errors, isSubmitting } = form.formState;
  // A language switch shows the messages already on screen in the new language.
  const locale = i18n.locale;
  const shown = useRef(locale);
  useEffect(() => {
    if (shown.current === locale) return;
    shown.current = locale;
    const invalid = Object.keys(form.formState.errors) as (keyof LoginValues)[];
    if (invalid.length > 0) void form.trigger(invalid);
  }, [locale, form]);
  // Already signed in (e.g. a bookmarked login link): go where `next` points.
  // A sign-out lands here before the cache is cleared: never bounce it back.
  const location = useLocation();
  const queryClient = useQueryClient();
  const signingOut = (location.state as { signedOut?: unknown } | null)?.signedOut === true;
  const signedIn = !signingOut && queryClient.getQueryData(queryKeys.me) !== undefined;

  const onSubmit = form.handleSubmit(async (values) => {
    setFormError(null);
    try {
      await login.mutateAsync(values);
      void navigate(safeNext(params.get("next")), { replace: true });
    } catch (error) {
      form.resetField("password");
      setFormError(error instanceof ApiError ? error.message : t("login.failed"));
    }
  });

  if (signedIn && !isSubmitting) {
    return <Navigate to={safeNext(params.get("next"))} replace />;
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-muted p-4">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <div className="flex items-start justify-between gap-2">
            <CardTitle as="h1">
              <Brand title={title} logoClassName="h-10" />
            </CardTitle>
            <LocaleSwitcher />
          </div>
          <p className="text-sm text-muted-foreground">{t("login.subtitle")}</p>
          {notice !== null && (
            // Host text (ADR-0031 §1): a plain text node, never markup; read before the form.
            <section
              aria-label={t("login.notice")}
              className="rounded-md border border-border bg-muted px-3 py-2"
            >
              <p className="text-sm whitespace-pre-line break-words">{notice}</p>
            </section>
          )}
        </CardHeader>
        <CardContent>
          <form
            className="flex flex-col gap-4"
            onSubmit={(event) => void onSubmit(event)}
            noValidate
          >
            {formError !== null && (
              <p
                role="alert"
                className="rounded-md border border-destructive px-3 py-2 text-sm text-destructive"
              >
                {formError}
              </p>
            )}
            <div className="flex flex-col gap-2">
              <Label htmlFor="username">{t("login.username")}</Label>
              <Input
                id="username"
                autoComplete="username"
                autoFocus
                aria-invalid={errors.username ? true : undefined}
                aria-describedby={errors.username ? "username-error" : undefined}
                {...form.register("username")}
              />
              {errors.username && (
                <p id="username-error" role="alert" className="text-sm text-destructive">
                  {errors.username.message}
                </p>
              )}
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="password">{t("login.password")}</Label>
              <Input
                id="password"
                type="password"
                autoComplete="current-password"
                aria-invalid={errors.password ? true : undefined}
                aria-describedby={errors.password ? "password-error" : undefined}
                {...form.register("password")}
              />
              {errors.password && (
                <p id="password-error" role="alert" className="text-sm text-destructive">
                  {errors.password.message}
                </p>
              )}
            </div>
            <Button type="submit" disabled={isSubmitting}>
              {isSubmitting ? t("login.signingIn") : t("login.signIn")}
            </Button>
          </form>
        </CardContent>
      </Card>
    </main>
  );
}
