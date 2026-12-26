import { ArrowLeft, Play, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";

import { ApiError } from "@/api/client";
import { isForbidden } from "@/api/errors";
import type { LinkCount, ModelMeta } from "@/api/contract.gen";
import {
  useCreateItem,
  useDeleteItem,
  useItem,
  useLinkCounts,
  queryKeys,
  useMeta,
  useUpdateItem,
} from "@/api/hooks";
import { PageHeading } from "@/app/PageHeading";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SetPasswordButton } from "@/features/account/SetPasswordDialog";
import { rowActions } from "@/features/actions/actions";
import { useActionRunner } from "@/features/actions/useActionRunner";
import { RecordForm, type Preset } from "@/features/form/RecordForm";
import { isOwnAccount, isProtectedAccount, withProtectedFields } from "@/features/record/account";
import { ProtectedBadge } from "@/features/record/ProtectedBadge";
import { ModelGate } from "@/features/model/ModelGate";
import { inSentence, recordKeyOf, routes } from "@/features/model/routes";
import { RelatedPanel } from "@/features/related/RelatedPanel";
import { cameFromPanel, parentLink, type ParentLink } from "@/features/related/related";
import { recordTitle } from "@/features/record/title";
import { useI18n } from "@/i18n/locale";
import type { Translator } from "@/i18n/translate";
import { toast } from "@/lib/toast";
import { hasUnsavedChanges, SKIP_GUARD } from "@/lib/unsaved";
import { NoAccessPage } from "@/pages/NoAccessPage";
import { NotFoundPage } from "@/pages/NotFoundPage";

function BackToList({ model }: { model: ModelMeta }) {
  return (
    <Link
      to={routes.list(model.identity)}
      className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft aria-hidden className="size-4" />
      {model.name_plural}
    </Link>
  );
}

function linkText(
  link: LinkCount,
  own: string,
  models: ModelMeta[],
  { plural }: Translator,
): string {
  if (link.identity === own) return plural("record.links", link.count, { label: link.label });
  const owner = models.find((model) => model.identity === link.identity)?.name_plural;
  return plural("record.ownerLinks", link.count, {
    owner: owner ?? link.identity,
    label: link.label,
  });
}

/** The confirmation text: what else the delete removes, then "cannot be undone". */
function DeleteDescription({
  identity,
  models,
  links,
}: {
  identity: string;
  models: ModelMeta[];
  links: ReturnType<typeof useLinkCounts>;
}) {
  const removed = links.data?.items.filter((link) => link.count > 0) ?? [];
  const i18n = useI18n();
  const { t } = i18n;
  return (
    <>
      {links.isPending && links.fetchStatus !== "idle" && <p>{t("record.counting")}</p>}
      {links.isError && <p>{t("record.countFailed")}</p>}
      {removed.length > 0 && (
        <>
          <p>{t("record.alsoRemoves")}</p>
          <ul className="my-2 list-disc pl-5">
            {removed.map((link) => (
              <li key={`${link.identity}\u0000${link.field}`}>
                {linkText(link, identity, models, i18n)}
              </li>
            ))}
          </ul>
        </>
      )}
      <p>{t("record.irreversible")}</p>
    </>
  );
}

/** Route element for `/models/:identity/new`. */
export function CreateRoute() {
  return <ModelGate>{(model) => <CreatePage key={model.identity} model={model} />}</ModelGate>;
}

function CreatePage({ model }: { model: ModelMeta }) {
  const [search] = useSearchParams();
  const models = useMeta().data?.models;
  // `?related_to=…&parent=…` from a related panel (ADR-0021); anything that
  // does not name a panel of this model opens the plain form.
  const link = models === undefined ? null : parentLink(search, model, models);
  if (link !== null && model.permissions.create) {
    return (
      <ChildCreatePage
        key={`${link.parent.identity}\u0000${link.panel.name}\u0000${link.key}`}
        model={model}
        link={link}
      />
    );
  }
  return (
    <CreateLayout model={model} back={<BackToList model={model} />}>
      <CreateForm model={model} />
    </CreateLayout>
  );
}

function CreateLayout({
  model,
  back,
  children,
}: {
  model: ModelMeta;
  back: ReactNode;
  children: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <section className="flex flex-col gap-4">
      {back}
      <PageHeading>{t("common.add", { name: inSentence(model.name) })}</PageHeading>
      {model.permissions.create ? (
        children
      ) : (
        <p role="alert">{t("record.addingDisabled", { name: inSentence(model.name_plural) })}</p>
      )}
    </section>
  );
}

function CreateForm({
  model,
  preset,
  returnTo,
}: {
  model: ModelMeta;
  preset?: Preset;
  /** Where to go after saving; the new record by default. */
  returnTo?: string;
}) {
  const navigate = useNavigate();
  const location = useLocation();
  const create = useCreateItem(model.identity);
  const { t } = useI18n();
  return (
    <RecordForm
      model={model}
      mode="create"
      preset={preset}
      submitLabel={t("record.create", { name: inSentence(model.name) })}
      onSubmit={(body) => create.mutateAsync(body)}
      onSaved={(row) => {
        toast.success(t("record.created", { name: model.name }));
        if (returnTo === undefined) {
          void navigate(routes.record(model.identity, row.pk), { replace: true });
        } else if (cameFromPanel(location.state)) {
          void navigate(-1); // back to the parent, not a second copy of it
        } else {
          void navigate(returnTo, { replace: true });
        }
      }}
    />
  );
}

/** A child's create page opened from its parent's panel: the FK is fixed to that parent. */
function ChildCreatePage({ model, link }: { model: ModelMeta; link: ParentLink }) {
  const { parent, panel, key } = link;
  const parentItem = useItem(parent.identity, key);
  const { t } = useI18n();
  const parentPath = routes.record(parent.identity, key);
  const title = recordTitle(parent, key, parentItem.data);
  const back = (
    <Link
      to={parentPath}
      className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft aria-hidden className="size-4" />
      {title}
    </Link>
  );
  if (parentItem.isPending) return <p role="status">{t("common.loading")}</p>;
  const value = parentItem.data?.data[parent.pk_field];
  if (parentItem.isError || value === undefined) {
    const missing = parentItem.error instanceof ApiError && parentItem.error.code === "not_found";
    return (
      <CreateLayout model={model} back={<BackToList model={model} />}>
        <p role="alert">
          {missing
            ? t("record.parentMissing", { name: inSentence(parent.name) })
            : t("record.loadFailed", { name: inSentence(parent.name) })}
        </p>
      </CreateLayout>
    );
  }
  return (
    <CreateLayout model={model} back={back}>
      <CreateForm
        model={model}
        preset={{ values: { [panel.fk_field]: value }, labels: { [panel.fk_field]: title } }}
        returnTo={parentPath}
      />
    </CreateLayout>
  );
}

/** Route element for `/models/:identity/items/:pk`. */
export function RecordRoute() {
  // Decoded once from the path, never from the param: React Router decodes
  // "%2F" in params a second time, which would open another record (ADR-0020).
  const pk = recordKeyOf(useLocation().pathname);
  if (pk === null) return <NotFoundPage />; // a broken escape names no record
  return (
    <ModelGate>
      {(model) => <RecordPage key={`${model.identity}\u0000${pk}`} model={model} pk={pk} />}
    </ModelGate>
  );
}

function RecordPage({ model, pk }: { model: ModelMeta; pk: string }) {
  const navigate = useNavigate();
  const { t } = useI18n();
  const item = useItem(model.identity, pk);
  const update = useUpdateItem(model.identity, pk);
  const remove = useDeleteItem(model.identity, pk);
  const { forget } = remove;
  // Set once this record is deleted. Its cache entry is dropped when the page
  // unmounts: navigations run in a transition, so the page can stay mounted
  // after `navigate()` resolves, and a mounted page whose query is removed
  // fetches the deleted record again (a 404).
  const deleted = useRef(false);
  useEffect(() => {
    deleted.current = false;
    return () => {
      if (deleted.current) forget();
    };
  }, [forget]);
  const meta = useMeta().data;
  const userId = meta?.user.id;
  const models = meta?.models ?? [];
  const [confirming, setConfirming] = useState(false);
  // Always asked: the server knows every field a delete affects (inheritance included).
  const links = useLinkCounts(model.identity, pk, confirming);
  const title = recordTitle(model, pk, item.data);
  const actions = useMemo(() => rowActions(model), [model]);
  // After an action ran, the form restarts from the record as refetched (the
  // action may have changed it), never from an older copy such as a save that
  // landed meanwhile.
  const [formVersion, setFormVersion] = useState(0);
  const queryClient = useQueryClient();
  const runner = useActionRunner(model, () => {
    void queryClient
      .refetchQueries(
        { queryKey: queryKeys.item(model.identity, pk), exact: true },
        {
          cancelRefetch: false, // join the refetch the action already started
        },
      )
      .then(() => {
        setFormVersion((version) => version + 1);
      });
  });

  if (item.isPending) return <p role="status">{t("common.loading")}</p>;
  if (item.isError) {
    if (item.error instanceof ApiError && item.error.code === "not_found") return <NotFoundPage />;
    if (isForbidden(item.error)) return <NoAccessPage />;
    return <p role="alert">{t("record.loadFailed", { name: inSentence(model.name) })}</p>;
  }

  // The server refuses these changes on one's own account (409 self_lockout).
  const own = isOwnAccount(model, item.data, userId);
  // A protected account (ADR-0031 §2): edits, deletes and set-password all get
  // 409 protected_account, so the page is read-only and offers none of them.
  const guarded = isProtectedAccount(item.data);
  const canEdit = model.permissions.edit && !guarded;
  const canDelete = model.permissions.delete && !own && !guarded;
  // Never on one's own record: that goes through "Change password".
  const canSetPassword = model.account?.set_password === true && !own && !guarded;
  const lockedFields = canEdit && (model.account?.protected_fields.length ?? 0) > 0;
  const ownHint =
    !own || guarded
      ? null
      : lockedFields
        ? t("record.ownAccount")
        : model.permissions.delete
          ? t("record.ownAccountDelete")
          : null;

  const deleteRecord = () => {
    remove.mutate(undefined, {
      onSuccess: () => {
        deleted.current = true;
        setConfirming(false);
        toast.success(t("record.deleted", { title }));
        // The record is gone: unsaved edits to it cannot be kept.
        void navigate(routes.list(model.identity), { replace: true, state: SKIP_GUARD });
      },
      onError: (error) => {
        setConfirming(false);
        toast.error(error instanceof ApiError ? error.message : t("record.deleteFailed"));
      },
    });
  };

  return (
    <section className="flex flex-col gap-4">
      <BackToList model={model} />
      <div className="flex flex-wrap items-center gap-3">
        <PageHeading>{title}</PageHeading>
        {guarded && <ProtectedBadge />}
      </div>
      {guarded && <p className="text-sm text-muted-foreground">{t("record.protectedAccount")}</p>}
      {!model.permissions.edit && (
        <p className="text-sm text-muted-foreground">
          {t("record.editingDisabled", { name: inSentence(model.name_plural) })}
        </p>
      )}
      {ownHint !== null && <p className="text-sm text-muted-foreground">{ownHint}</p>}
      {actions.length > 0 && (
        <div role="toolbar" aria-label={t("common.actions")} className="flex flex-wrap gap-2">
          {actions.map((action) => (
            <Button
              key={action.name}
              variant="outline"
              size="sm"
              className={action.destructive ? "text-destructive" : undefined}
              disabled={runner.running || update.isPending}
              onClick={() => {
                runner.request(action, [pk], hasUnsavedChanges() ? t("record.unsavedLost") : null);
              }}
            >
              <Play aria-hidden className="size-4" />
              {action.label}
            </Button>
          ))}
        </div>
      )}
      {runner.dialog}
      <RecordForm
        key={formVersion}
        model={own ? withProtectedFields(model) : model}
        mode="edit"
        row={item.data}
        readOnly={!canEdit}
        submitLabel={t("record.save")}
        onSubmit={(body) => update.mutateAsync(body)}
        onSaved={() => {
          toast.success(t("record.saved"));
        }}
        actions={
          canDelete || canSetPassword ? (
            <>
              {canSetPassword && (
                <SetPasswordButton identity={model.identity} pk={pk} title={title} />
              )}
              {canDelete && (
                <Button
                  type="button"
                  variant="outline"
                  className="ml-auto text-destructive"
                  onClick={() => {
                    setConfirming(true);
                  }}
                >
                  <Trash2 aria-hidden className="size-4" />
                  {t("record.delete")}
                </Button>
              )}
            </>
          ) : undefined
        }
      />
      <ConfirmDialog
        open={confirming}
        title={t("record.deleteConfirm", { title })}
        description={<DeleteDescription identity={model.identity} models={models} links={links} />}
        confirmLabel={remove.isPending ? t("record.deleting") : t("record.delete")}
        destructive
        busy={remove.isPending}
        onConfirm={deleteRecord}
        onCancel={() => {
          setConfirming(false);
        }}
      />
      {model.related.map((panel) => {
        const child = models.find((entry) => entry.identity === panel.target_identity);
        return child === undefined ? null : (
          <RelatedPanel
            key={panel.name}
            parent={model}
            parentKey={pk}
            panel={panel}
            child={child}
          />
        );
      })}
    </section>
  );
}
