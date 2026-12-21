"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { ChevronLeft, Download, FileText, ImagePlus, Trash2 } from "lucide-react";
import { cn } from "cn";

import { WarrantyChip } from "@/components/assets/warranty-chip";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { callApi } from "@/lib/api";
import {
  PHOTO_TYPES,
  assetsBackHref,
  brandModel,
  invoiceFileUrl,
  kindLabel,
  parseAssetDetail,
  periodLabel,
  photoErrorMessage,
  photoUrl,
  sourceLabel,
  warrantyBody,
  warrantyForm,
  warrantyFormProblem,
  type AssetDetail as Detail,
  type AssetStatus,
  type Warranty,
  type WarrantyForm,
  type WarrantyKind,
} from "@/lib/assets";
import { formatInvoiceDate, formatTotal } from "@/lib/invoices";

/**
 * One asset (S-20.2): what was bought and where, its warranties (editable: the source becomes
 * "Set by you"), photos of warranty cards or serial labels, and whether it was sold or disposed.
 */
export function AssetDetail() {
  const { id } = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const back = assetsBackHref(searchParams.get("from"));

  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", `/assets/${encodeURIComponent(id)}`).then((result) => {
      if (!live) return;
      if (result.ok) setDetail(parseAssetDetail(result.data));
      else setError(result.message);
    });
    return () => {
      live = false;
    };
  }, [id]);

  return (
    <div className="flex flex-col gap-4">
      <Link
        href={back}
        className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ChevronLeft className="size-4" aria-hidden />
        Back to assets
      </Link>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {!detail && !error && <p className="text-sm text-muted-foreground">Loading…</p>}
      {detail && <AssetView detail={detail} onChange={setDetail} />}
    </div>
  );
}

function AssetView({ detail, onChange }: { detail: Detail; onChange: (d: Detail) => void }) {
  const standard = detail.warranties.find((w) => w.kind === "standard");
  const extended = detail.warranties.find((w) => w.kind === "extended");
  return (
    <>
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-semibold">{detail.item}</h1>
          <WarrantyChip row={detail} />
        </div>
        {brandModel(detail) && (
          <p className="text-sm text-muted-foreground">{brandModel(detail)}</p>
        )}
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-2">
        <div className="flex flex-col gap-4">
          <Section title="Purchase">
            <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
              <Row label="Price">{formatTotal(detail.price, detail.currency, detail.priceAed)}</Row>
              <Row label="Merchant">{detail.merchant ?? "Unknown merchant"}</Row>
              <Row label="Date">{formatInvoiceDate(detail.date)}</Row>
              {detail.category && <Row label="Category">{detail.category}</Row>}
              {detail.invoiceNo && <Row label="Invoice number">{detail.invoiceNo}</Row>}
              {detail.serialNo && <Row label="Serial or IMEI">{detail.serialNo}</Row>}
              <Row label="Paid with">
                {detail.paidWith ?? (
                  <span className="text-muted-foreground">Shown once statements are added</span>
                )}
              </Row>
            </dl>
            <div className="mt-4 flex flex-wrap gap-2">
              <a
                href={invoiceFileUrl(detail.documentId)}
                download={detail.documentFilename}
                data-testid="download-invoice"
                className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
              >
                <Download aria-hidden />
                Download invoice
              </a>
              <Link
                href={`/invoices/${encodeURIComponent(detail.invoiceId)}`}
                className={cn(buttonVariants({ variant: "ghost", size: "sm" }))}
              >
                <FileText aria-hidden />
                Open invoice
              </Link>
            </div>
          </Section>

          <PhotoSection detail={detail} onChange={onChange} />
        </div>
        <div className="flex flex-col gap-4">
          <WarrantySection
            kind="standard"
            warranty={standard}
            detail={detail}
            onChange={onChange}
          />
          <WarrantySection
            kind="extended"
            warranty={extended}
            detail={detail}
            onChange={onChange}
            fallbackStart={standard?.endsOn}
          />
          <StatusSection detail={detail} onChange={onChange} />
        </div>
      </div>
    </>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-3 rounded-xl border p-4" aria-label={title}>
      <h2 className="font-medium">{title}</h2>
      {children}
    </section>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd>{children}</dd>
    </>
  );
}

function WarrantySection({
  kind,
  warranty,
  detail,
  onChange,
  fallbackStart,
}: {
  kind: WarrantyKind;
  warranty: Warranty | undefined;
  detail: Detail;
  onChange: (d: Detail) => void;
  fallbackStart?: string;
}) {
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<WarrantyForm>(() =>
    warrantyForm(warranty, fallbackStart ?? detail.date ?? ""),
  );
  const [problem, setProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const title = kindLabel(kind);

  function start() {
    setForm(warrantyForm(warranty, fallbackStart ?? detail.date ?? ""));
    setProblem(null);
    setEditing(true);
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    const found = warrantyFormProblem(form);
    if (found) {
      setProblem(found);
      return;
    }
    setSaving(true);
    const result = await callApi<unknown>(
      "PUT",
      `/assets/${encodeURIComponent(detail.id)}/warranties/${kind}`,
      warrantyBody(form),
    );
    setSaving(false);
    if (!result.ok) {
      setProblem(result.message);
      return;
    }
    onChange(parseAssetDetail(result.data));
    setEditing(false);
  }

  if (!editing && !warranty && kind === "extended") {
    return (
      <Section title={title}>
        <p className="text-sm text-muted-foreground">None bought.</p>
        <Button type="button" variant="outline" size="sm" className="w-fit" onClick={start}>
          Add extended warranty
        </Button>
      </Section>
    );
  }

  if (!editing) {
    return (
      <Section title={title}>
        {warranty ? (
          <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
            <Row label="Period">{periodLabel(warranty.periodMonths)}</Row>
            <Row label="From">{formatInvoiceDate(warranty.startsOn)}</Row>
            <Row label="Until">{formatInvoiceDate(warranty.endsOn)}</Row>
            <Row label="Source">{sourceLabel(warranty.source)}</Row>
            {warranty.provider && <Row label="Provider">{warranty.provider}</Row>}
            {warranty.serialNo && <Row label="Serial or IMEI">{warranty.serialNo}</Row>}
            {warranty.returnBy && (
              <Row label="Return by">{formatInvoiceDate(warranty.returnBy)}</Row>
            )}
          </dl>
        ) : (
          <p className="text-sm text-muted-foreground">No warranty found on the invoice.</p>
        )}
        <Button type="button" variant="outline" size="sm" className="w-fit" onClick={start}>
          {warranty ? "Edit" : "Add warranty"}
        </Button>
      </Section>
    );
  }

  const field = (key: keyof WarrantyForm) => ({
    id: `${kind}-${key}`,
    value: form[key],
    onChange: (e: React.ChangeEvent<HTMLInputElement>) =>
      setForm({ ...form, [key]: e.target.value }),
  });

  return (
    <Section title={title}>
      <form className="grid grid-cols-2 gap-3" onSubmit={save} noValidate>
        <div className="flex flex-col gap-1">
          <Label htmlFor={`${kind}-periodMonths`}>Months</Label>
          <Input type="number" inputMode="numeric" min={1} max={600} {...field("periodMonths")} />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor={`${kind}-startsOn`}>Starts on</Label>
          <Input type="date" {...field("startsOn")} />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor={`${kind}-provider`}>Provider</Label>
          <Input maxLength={200} placeholder="Manufacturer" {...field("provider")} />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor={`${kind}-serialNo`}>Serial or IMEI</Label>
          <Input maxLength={200} {...field("serialNo")} />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor={`${kind}-returnBy`}>Return by</Label>
          <Input type="date" {...field("returnBy")} />
        </div>
        {problem && (
          <p role="alert" className="col-span-2 text-sm text-destructive">
            {problem}
          </p>
        )}
        <div className="col-span-2 flex gap-2">
          <Button type="submit" size="sm" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
          <Button type="button" variant="ghost" size="sm" onClick={() => setEditing(false)}>
            Cancel
          </Button>
        </div>
      </form>
    </Section>
  );
}

function StatusSection({ detail, onChange }: { detail: Detail; onChange: (d: Detail) => void }) {
  const [status, setStatus] = useState<AssetStatus>(detail.status);
  const [on, setOn] = useState(detail.statusOn ?? "");
  const [problem, setProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const changed =
    status !== detail.status || (status !== "owned" && on !== (detail.statusOn ?? ""));

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    const result = await callApi<unknown>(
      "PUT",
      `/assets/${encodeURIComponent(detail.id)}/status`,
      { status, on: status === "owned" ? null : on || null },
    );
    setSaving(false);
    if (!result.ok) {
      setProblem(result.message);
      return;
    }
    const next = parseAssetDetail(result.data);
    setProblem(null);
    setOn(next.statusOn ?? "");
    onChange(next);
  }

  return (
    <Section title="Status">
      <form className="grid grid-cols-2 gap-3" onSubmit={save}>
        <div className="flex flex-col gap-1">
          <Label htmlFor="asset-status">Do you still have it?</Label>
          <NativeSelect
            id="asset-status"
            value={status}
            onChange={(e) => setStatus(e.target.value as AssetStatus)}
          >
            <option value="owned">Yes, I own it</option>
            <option value="sold">No, I sold it</option>
            <option value="disposed">No, I disposed of it</option>
          </NativeSelect>
        </div>
        {status !== "owned" && (
          <div className="flex flex-col gap-1">
            <Label htmlFor="asset-status-on">On</Label>
            <Input
              id="asset-status-on"
              type="date"
              value={on}
              onChange={(e) => setOn(e.target.value)}
            />
          </div>
        )}
        {problem && (
          <p role="alert" className="col-span-2 text-sm text-destructive">
            {problem}
          </p>
        )}
        <div className="col-span-2">
          <Button type="submit" size="sm" disabled={!changed || saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </div>
      </form>
    </Section>
  );
}

function PhotoSection({ detail, onChange }: { detail: Detail; onChange: (d: Detail) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function upload(files: FileList | null) {
    if (!files?.length) return;
    setBusy(true);
    setProblem(null);
    let latest: Detail | null = null;
    for (const file of Array.from(files)) {
      const body = new FormData();
      body.append("file", file);
      let res: Response;
      try {
        res = await fetch(`/api/assets/${encodeURIComponent(detail.id)}/photos`, {
          method: "POST",
          body,
        });
      } catch {
        setProblem(photoErrorMessage(0, null));
        break;
      }
      const json: unknown = await res.json().catch(() => null);
      if (res.status === 401) {
        // Same as `callApi`: a full load, so the signed-out state is clean.
        // eslint-disable-next-line @next/next/no-location-assign-relative-destination
        window.location.assign("/sign-in");
        return;
      }
      if (!res.ok) {
        setProblem(photoErrorMessage(res.status, json));
        break;
      }
      latest = parseAssetDetail(json);
    }
    if (latest) onChange(latest);
    setBusy(false);
    if (input.current) input.current.value = "";
  }

  async function remove(photoId: string) {
    const result = await callApi<unknown>(
      "DELETE",
      `/assets/${encodeURIComponent(detail.id)}/photos/${encodeURIComponent(photoId)}`,
    );
    if (!result.ok) {
      setProblem(result.message);
      return;
    }
    onChange({ ...detail, photos: detail.photos.filter((p) => p.id !== photoId) });
  }

  return (
    <Section title="Photos">
      <p className="text-sm text-muted-foreground">
        Warranty cards, serial labels or the box. Up to 10.
      </p>
      {detail.photos.length > 0 && (
        <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          {detail.photos.map((photo) => (
            <li key={photo.id} className="group relative" data-testid="asset-photo">
              <a href={photoUrl(detail.id, photo.id)} target="_blank" rel="noreferrer">
                {/* eslint-disable-next-line @next/next/no-img-element -- served by the API, private */}
                <img
                  src={photoUrl(detail.id, photo.id)}
                  alt={photo.filename}
                  width={photo.width}
                  height={photo.height}
                  className="aspect-square w-full rounded-lg border object-cover"
                />
              </a>
              <Button
                type="button"
                variant="secondary"
                size="icon"
                aria-label={`Remove ${photo.filename}`}
                className="absolute top-1.5 right-1.5 size-7"
                onClick={() => void remove(photo.id)}
              >
                <Trash2 className="size-3.5" aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}
      {problem && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      <input
        ref={input}
        type="file"
        accept={PHOTO_TYPES}
        multiple
        className="hidden"
        data-testid="photo-input"
        onChange={(e) => void upload(e.target.files)}
      />
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="w-fit"
        disabled={busy || detail.photos.length >= 10}
        onClick={() => input.current?.click()}
      >
        <ImagePlus aria-hidden />
        {busy ? "Adding…" : "Add photos"}
      </Button>
    </Section>
  );
}
