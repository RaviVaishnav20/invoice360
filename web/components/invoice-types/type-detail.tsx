"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ChevronLeft, FlaskConical, Loader2, Pencil, Plus, RotateCcw, X } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { formatWhen } from "@/lib/admin";
import { callApi } from "@/lib/api";
import {
  activationLabel,
  canOverride,
  changedFields,
  diffLineKind,
  formatChange,
  formatPct,
  formatPoints,
  formatRatio,
  gateSummary,
  originLabel,
  parseGate,
  parseDiff,
  parseSamples,
  parseSchemaInput,
  parseTestResult,
  parseTypeDetail,
  rollbackTarget,
  rolledBackLabel,
  showValue,
  testingGates,
  type Gate,
  type Sample,
  type TestResult,
  type TypeDetail,
  type TypeVersion,
  type VersionDiff,
} from "@/lib/invoice-types";
import { formatInvoiceDate, formatMoney } from "@/lib/invoices";

type Notice = { kind: "ok" | "error"; text: string };

const POLL_MS = 2000;

const json = (value: unknown) => JSON.stringify(value, null, 2);

/** One registry type (S-10.3): versions, diffs, new versions, activate and roll back, aliases and
 * "Test on sample". Activate runs the regression gate first (S-33.1): the page polls until the
 * test finishes, shows each version's result, and offers "Activate anyway" with a reason. */
export function TypeDetailView() {
  const { key: rawKey } = useParams<{ key: string }>();
  const key = decodeURIComponent(rawKey);
  const base = `/admin/types/${encodeURIComponent(key)}`;

  const [detail, setDetail] = useState<TypeDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);
  const [viewing, setViewing] = useState<number | null>(null);
  const [editing, setEditing] = useState<TypeVersion | null>(null);
  const [testVersion, setTestVersion] = useState<number | null>(null);

  const reload = useCallback(async () => {
    const result = await callApi<unknown>("GET", base);
    if (!result.ok) {
      setLoadError(result.message);
      return;
    }
    const parsed = parseTypeDetail(result.data);
    setDetail(parsed);
    setViewing((v) => v ?? parsed?.activeVersion ?? parsed?.versions.at(-1)?.version ?? null);
  }, [base]);

  useEffect(() => {
    // Initial load from the API; state is set once the request resolves.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [reload]);

  // While a version is being tested, reload until its result is in, then say what it was.
  const testing = detail ? testingGates(detail).join(",") : "";
  const watched = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!detail) return;
    for (const id of testingGates(detail)) watched.current.add(id);
    const finished = detail.versions.find(
      (v) => v.gate && v.gate.status !== "testing" && watched.current.has(v.gate.id),
    );
    if (finished?.gate) {
      watched.current.delete(finished.gate.id);
      const failed = ["refused", "failed", "cancelled"].includes(finished.gate.status);
      setNotice({
        kind: failed ? "error" : "ok",
        text: `v${finished.version}: ${gateSummary(finished.gate)}`,
      });
      setViewing(finished.version);
    }
  }, [detail]);
  useEffect(() => {
    if (!testing) return;
    const timer = window.setInterval(() => void reload(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [testing, reload]);

  async function startActivation(version: number) {
    if (
      !window.confirm(
        `Activate v${version}? It is tested on reviewed invoices first, and switched on only if it scores as well as the active version.`,
      )
    )
      return;
    setBusy(true);
    setNotice(null);
    const result = await callApi<unknown>("POST", `${base}/versions/${version}/activate`);
    setBusy(false);
    if (!result.ok) {
      setNotice({ kind: "error", text: result.message });
    } else {
      const gate = parseGate(result.data);
      if (gate?.status === "testing") {
        watched.current.add(gate.id);
        setNotice({ kind: "ok", text: `Testing v${version} on reviewed invoices…` });
      } else if (gate) {
        const failed = ["refused", "failed", "cancelled"].includes(gate.status);
        setNotice({ kind: failed ? "error" : "ok", text: `v${version}: ${gateSummary(gate)}` });
      }
      setViewing(version);
    }
    await reload();
  }

  async function change(
    call: () => ReturnType<typeof callApi>,
    done: string,
    confirmText?: string,
  ): Promise<boolean> {
    if (confirmText && !window.confirm(confirmText)) return false;
    setBusy(true);
    setNotice(null);
    const result = await call();
    setBusy(false);
    setNotice(result.ok ? { kind: "ok", text: done } : { kind: "error", text: result.message });
    await reload();
    return result.ok;
  }

  if (loadError) {
    return (
      <div className="flex flex-col gap-4">
        <BackLink />
        <p role="alert" className="text-sm text-destructive">
          {loadError}
        </p>
      </div>
    );
  }
  if (!detail) {
    return <div aria-busy="true" className="h-40 animate-pulse rounded-xl bg-muted" />;
  }

  const active = detail.versions.find((v) => v.isActive) ?? null;
  const back = rollbackTarget(detail);
  const shown = detail.versions.find((v) => v.version === viewing) ?? null;

  return (
    <div className="flex flex-col gap-6">
      <BackLink />
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">{detail.displayName}</h1>
          <p data-testid="type-key" className="font-mono text-xs text-muted-foreground">
            {detail.key}
          </p>
          <p className="mt-1 text-sm text-muted-foreground">
            {[
              detail.country,
              detail.category,
              detail.docKind,
              originLabel(detail.origin),
              `${detail.documentsProcessed} documents`,
              `needs review ${formatPct(detail.needsReviewPct)}`,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
        </div>
        {back && (
          <Button
            variant="outline"
            disabled={busy}
            onClick={() =>
              void change(
                () => callApi("POST", `${base}/rollback`),
                back.to === null
                  ? `Rolled back from v${back.from}. New documents use the generic extractor.`
                  : `Rolled back from v${back.from} to v${back.to}.`,
                `Roll back from v${back.from} to ${back.to === null ? "the generic extractor" : `v${back.to}`}? It is switched off and won't be switched on again automatically.`,
              )
            }
          >
            <RotateCcw aria-hidden />
            Roll back
          </Button>
        )}
      </div>

      {notice && (
        <div
          role={notice.kind === "error" ? "alert" : "status"}
          className={cn(
            "rounded-lg border px-3 py-2 text-sm",
            notice.kind === "error" && "border-destructive/40 text-destructive",
          )}
        >
          {notice.text}
        </div>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Versions</CardTitle>
          <CardDescription>
            A saved version never changes. Edits are saved as a new one.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {detail.versions.map((v) => (
            <div
              key={v.id}
              data-testid="version-row"
              className={cn(
                "flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2",
                viewing === v.version && "border-ring",
              )}
            >
              <button
                type="button"
                className="flex flex-col text-left"
                onClick={() => setViewing(v.version)}
              >
                <span className="flex items-center gap-2 font-medium">
                  v{v.version}
                  {v.isActive && (
                    <span className="rounded-full bg-primary px-2 py-0.5 text-xs text-primary-foreground">
                      Active
                    </span>
                  )}
                  {v.rolledBackAt && (
                    <span className="rounded-full bg-muted px-2 py-0.5 text-xs">
                      {rolledBackLabel(v.rolledBackBy)}
                    </span>
                  )}
                </span>
                <span className="text-xs text-muted-foreground">
                  {v.source ?? "Edited by an admin"} · saved {formatWhen(v.createdAt)}
                  {v.isActive && v.activatedAt
                    ? ` · active since ${formatWhen(v.activatedAt)} ${activationLabel(v.activation)}`
                    : ""}
                </span>
                {v.gate && <GateLine gate={v.gate} />}
              </button>
              <div className="flex flex-wrap gap-2">
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setEditing(v);
                    setNotice(null);
                  }}
                >
                  <Pencil aria-hidden />
                  Edit as new version
                </Button>
                <Button size="sm" variant="outline" onClick={() => setTestVersion(v.version)}>
                  <FlaskConical aria-hidden />
                  Test
                </Button>
                {!v.isActive && (
                  <Button
                    size="sm"
                    disabled={busy || testing !== ""}
                    onClick={() => void startActivation(v.version)}
                  >
                    {v.gate?.status === "testing" && (
                      <Loader2 aria-hidden className="animate-spin" />
                    )}
                    {v.gate?.status === "testing" ? "Testing…" : "Activate"}
                  </Button>
                )}
              </div>
            </div>
          ))}
        </CardContent>
      </Card>

      {editing && (
        <VersionEditor
          key={editing.id}
          from={editing}
          busy={busy}
          onCancel={() => setEditing(null)}
          onSave={async (prompt, schemaExt) => {
            setBusy(true);
            setNotice(null);
            const result = await callApi<{ version?: number }>("POST", `${base}/versions`, {
              base_version: editing.version,
              prompt,
              schema_ext: schemaExt,
            });
            setBusy(false);
            if (!result.ok) {
              setNotice({ kind: "error", text: result.message });
              return;
            }
            const number = result.data.version ?? null;
            setNotice({
              kind: "ok",
              text: `Saved as v${number}. Test it on a sample, then activate it.`,
            });
            setEditing(null);
            setViewing(number);
            setTestVersion(number);
            await reload();
          }}
        />
      )}

      {shown?.gate && shown.gate.status !== "testing" && (
        <GateCard
          key={shown.gate.id}
          version={shown}
          gate={shown.gate}
          busy={busy}
          onOverride={(reason) =>
            change(
              () =>
                callApi("POST", `${base}/versions/${shown.version}/override`, {
                  reason,
                }),
              `v${shown.version} is now active. Your reason is in the audit log.`,
            )
          }
        />
      )}

      {shown && <VersionView version={shown} />}

      <DiffCard key={detail.versions.length} base={base} versions={detail.versions} />

      <TestCard
        base={base}
        family={detail.family}
        versions={detail.versions}
        version={testVersion ?? active?.version ?? null}
        onVersion={setTestVersion}
      />

      <AliasesCard
        detail={detail}
        busy={busy}
        onAdd={(alias) =>
          change(
            () => callApi("POST", `${base}/aliases`, { alias }),
            `Added the alias “${alias.trim()}”.`,
          )
        }
        onRemove={(id, alias) =>
          void change(
            () => callApi("DELETE", `${base}/aliases/${encodeURIComponent(id)}`),
            `Removed the alias “${alias}”.`,
            `Remove the alias “${alias}”?`,
          )
        }
      />
    </div>
  );
}

function BackLink() {
  return (
    <Link
      href="/invoice-types"
      className="flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ChevronLeft aria-hidden className="size-4" />
      Invoice types
    </Link>
  );
}

function Pre({ children, label }: { children: string; label: string }) {
  return (
    <pre
      aria-label={label}
      className="max-h-96 overflow-auto rounded-lg bg-muted p-3 font-mono text-xs whitespace-pre-wrap"
    >
      {children}
    </pre>
  );
}

const GATE_FAILED = new Set(["refused", "failed", "cancelled"]);

function GateLine({ gate }: { gate: Gate }) {
  return (
    <span
      data-testid="gate-line"
      className={cn(
        "flex items-center gap-1 text-xs",
        GATE_FAILED.has(gate.status) ? "text-destructive" : "text-muted-foreground",
      )}
    >
      {gate.status === "testing" && <Loader2 aria-hidden className="size-3 animate-spin" />}
      {gateSummary(gate)}
    </span>
  );
}

function GateCard({
  version,
  gate,
  busy,
  onOverride,
}: {
  version: TypeVersion;
  gate: Gate;
  busy: boolean;
  onOverride: (reason: string) => Promise<boolean>;
}) {
  const [reason, setReason] = useState("");
  const baseline = gate.baselineVersion === null ? "Active" : `v${gate.baselineVersion}`;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (reason.trim().length < 3) return;
    if (!window.confirm(`Activate v${version.version} even though it failed its test?`)) return;
    void onOverride(reason.trim());
  }

  return (
    <Card data-testid="gate-card">
      <CardHeader>
        <CardTitle>Test before switching on</CardTitle>
        <CardDescription>
          {gateSummary(gate)}
          {gate.checks.length > 0 &&
            ` Compared on ${gate.documents ?? 0} reviewed invoices; a drop of more than ${formatPoints(gate.tolerance)} fails.`}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {gate.checks.length > 0 && (
          <div className="overflow-x-auto rounded-xl border">
            <table className="w-full text-sm [&_td]:px-2 [&_td]:py-2 [&_th]:px-2 [&_th]:py-2 sm:[&_td]:px-3 sm:[&_th]:px-3">
              <thead className="bg-muted/50 text-left">
                <tr>
                  <th className="font-medium">Metric</th>
                  <th className="text-right font-medium">{baseline}</th>
                  <th className="text-right font-medium">v{version.version}</th>
                  <th className="text-right font-medium">Change</th>
                </tr>
              </thead>
              <tbody>
                {gate.checks.map((c) => (
                  <tr
                    key={c.name}
                    data-testid="gate-check"
                    className={cn("border-t", c.failed && "text-destructive")}
                  >
                    <td>
                      <span className="block">{c.label}</span>
                      {c.failed && <span className="block text-xs font-medium">Failed</span>}
                    </td>
                    <td className="text-right whitespace-nowrap tabular-nums">
                      {formatRatio(c.baseline)}
                    </td>
                    <td className="text-right font-medium whitespace-nowrap tabular-nums">
                      {formatRatio(c.candidate)}
                    </td>
                    <td className="text-right whitespace-nowrap tabular-nums">
                      {formatChange(c.drop)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {canOverride(version) && (
          <form className="flex flex-col gap-2" onSubmit={submit}>
            <Label htmlFor="override-reason">Activate anyway</Label>
            <p className="text-xs text-muted-foreground">
              Say why. Your reason is saved in the audit log.
            </p>
            <div className="flex flex-wrap gap-2">
              <Input
                id="override-reason"
                value={reason}
                maxLength={500}
                onChange={(e) => setReason(e.target.value)}
                placeholder="e.g. the drop is on totals that v3 fixes"
                className="min-w-64 flex-1"
              />
              <Button
                type="submit"
                variant="destructive"
                disabled={busy || reason.trim().length < 3}
              >
                Activate anyway
              </Button>
            </div>
          </form>
        )}
      </CardContent>
    </Card>
  );
}

function VersionView({ version }: { version: TypeVersion }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>v{version.version}</CardTitle>
        <CardDescription>Prompt, extension schema and results.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <section className="flex flex-col gap-1">
          <h3 className="text-sm font-medium">Prompt</h3>
          <Pre label="Prompt">{version.prompt}</Pre>
        </section>
        <section className="flex flex-col gap-1">
          <h3 className="text-sm font-medium">Extension schema</h3>
          {version.schemaExt ? (
            <Pre label="Extension schema">{json(version.schemaExt)}</Pre>
          ) : (
            <p className="text-sm text-muted-foreground">None: base and category fields only.</p>
          )}
        </section>
        <div className="grid gap-4 md:grid-cols-2">
          <section className="flex flex-col gap-1">
            <h3 className="text-sm font-medium">Eval scores</h3>
            {version.evalScores ? (
              <Pre label="Eval scores">{json(version.evalScores)}</Pre>
            ) : (
              <p className="text-sm text-muted-foreground">None yet.</p>
            )}
          </section>
          <section className="flex flex-col gap-1">
            <h3 className="text-sm font-medium">Background test</h3>
            {version.shadowResults ? (
              <Pre label="Background test">{json(version.shadowResults)}</Pre>
            ) : (
              <p className="text-sm text-muted-foreground">None yet.</p>
            )}
          </section>
        </div>
      </CardContent>
    </Card>
  );
}

function VersionEditor({
  from,
  busy,
  onCancel,
  onSave,
}: {
  from: TypeVersion;
  busy: boolean;
  onCancel: () => void;
  onSave: (prompt: string, schemaExt: Record<string, unknown> | null) => Promise<void>;
}) {
  const [prompt, setPrompt] = useState(from.prompt);
  const [schema, setSchema] = useState(from.schemaExt ? json(from.schemaExt) : "");
  const [problem, setProblem] = useState<string | null>(null);

  function submit(event: FormEvent) {
    event.preventDefault();
    const parsed = parseSchemaInput(schema);
    if (!parsed.ok) {
      setProblem(parsed.message);
      return;
    }
    setProblem(null);
    void onSave(prompt, parsed.value);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>New version from v{from.version}</CardTitle>
        <CardDescription>
          Saved switched off. Keep {"{category}"} and {"{region_rules}"} in the prompt.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form className="flex flex-col gap-3" onSubmit={submit}>
          <div className="flex flex-col gap-1">
            <Label htmlFor="version-prompt">Prompt</Label>
            <textarea
              id="version-prompt"
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              rows={16}
              className="rounded-lg border border-input bg-transparent p-2 font-mono text-xs"
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="version-schema">Extension schema (JSON, empty for none)</Label>
            <textarea
              id="version-schema"
              value={schema}
              onChange={(e) => setSchema(e.target.value)}
              rows={12}
              className="rounded-lg border border-input bg-transparent p-2 font-mono text-xs"
            />
          </div>
          {problem && (
            <p role="alert" className="text-sm text-destructive">
              {problem}
            </p>
          )}
          <div className="flex gap-2">
            <Button type="submit" disabled={busy}>
              {busy && <Loader2 aria-hidden className="animate-spin" />}
              Save as new version
            </Button>
            <Button type="button" variant="outline" onClick={onCancel}>
              Cancel
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function DiffLines({ lines, label }: { lines: string[]; label: string }) {
  if (!lines.length) return <p className="text-sm text-muted-foreground">{label}: no changes.</p>;
  return (
    <section className="flex flex-col gap-1">
      <h3 className="text-sm font-medium">{label}</h3>
      <pre
        aria-label={`${label} diff`}
        className="max-h-96 overflow-auto rounded-lg bg-muted p-3 font-mono text-xs"
      >
        {lines.map((line, i) => {
          const kind = diffLineKind(line);
          return (
            <div
              key={i}
              className={cn(
                "whitespace-pre-wrap",
                kind === "add" && "bg-green-500/15 text-green-800 dark:text-green-300",
                kind === "remove" && "bg-red-500/15 text-red-800 dark:text-red-300",
                (kind === "hunk" || kind === "header") && "text-muted-foreground",
              )}
            >
              {line || " "}
            </div>
          );
        })}
      </pre>
    </section>
  );
}

function DiffCard({ base, versions }: { base: string; versions: TypeVersion[] }) {
  const numbers = versions.map((v) => v.version);
  const [from, setFrom] = useState(numbers.at(-2) ?? numbers[0] ?? 1);
  const [to, setTo] = useState(numbers.at(-1) ?? 1);
  const [diff, setDiff] = useState<VersionDiff | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (numbers.length < 2) return null;

  async function show() {
    setError(null);
    const result = await callApi<unknown>("GET", `${base}/diff?from=${from}&to=${to}`);
    if (result.ok) setDiff(parseDiff(result.data));
    else setError(result.message);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Compare versions</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="flex flex-wrap items-end gap-2">
          <div className="flex flex-col gap-1">
            <Label htmlFor="diff-from">From</Label>
            <NativeSelect
              id="diff-from"
              value={from}
              onChange={(e) => setFrom(Number(e.target.value))}
            >
              {numbers.map((n) => (
                <option key={n} value={n}>
                  v{n}
                </option>
              ))}
            </NativeSelect>
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="diff-to">To</Label>
            <NativeSelect id="diff-to" value={to} onChange={(e) => setTo(Number(e.target.value))}>
              {numbers.map((n) => (
                <option key={n} value={n}>
                  v{n}
                </option>
              ))}
            </NativeSelect>
          </div>
          <Button variant="outline" onClick={() => void show()}>
            Show changes
          </Button>
        </div>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {diff && (
          <>
            <DiffLines lines={diff.prompt} label="Prompt" />
            <DiffLines lines={diff.schema} label="Extension schema" />
          </>
        )}
      </CardContent>
    </Card>
  );
}

function sampleLabel(s: Sample): string {
  const parts = [
    s.merchant ?? "Unknown merchant",
    formatInvoiceDate(s.date),
    formatMoney(s.grandTotal, s.currency),
    s.typeKey ? `${s.typeKey} v${s.typeVersion}` : "no type",
  ];
  return parts.filter(Boolean).join(" · ");
}

function TestCard({
  base,
  family,
  versions,
  version,
  onVersion,
}: {
  base: string;
  family: string;
  versions: TypeVersion[];
  version: number | null;
  onVersion: (n: number) => void;
}) {
  const [samples, setSamples] = useState<Sample[] | null>(null);
  const [documentId, setDocumentId] = useState("");
  const [result, setResult] = useState<TestResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", "/admin/types/samples").then((r) => {
      if (!live) return;
      const list = r.ok ? parseSamples(r.data) : [];
      setSamples(list);
      setDocumentId((d) => d || list[0]?.documentId || "");
    });
    return () => {
      live = false;
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  if (family !== "invoice") return null;

  async function poll(testId: string) {
    const r = await callApi<unknown>("GET", `/admin/type-tests/${encodeURIComponent(testId)}`);
    if (!r.ok) {
      setError(r.message);
      setResult(null);
      return;
    }
    const parsed = parseTestResult(r.data);
    setResult(parsed);
    if (parsed?.status === "pending") timer.current = setTimeout(() => void poll(testId), POLL_MS);
  }

  async function run() {
    if (version === null || !documentId) return;
    if (timer.current) clearTimeout(timer.current);
    setError(null);
    setResult({ status: "pending" });
    const r = await callApi<{ test_id?: string }>("POST", `${base}/versions/${version}/test`, {
      document_id: documentId,
    });
    if (!r.ok || !r.data.test_id) {
      setResult(null);
      setError(r.ok ? "Something went wrong. Try again in a moment." : r.message);
      return;
    }
    await poll(r.data.test_id);
  }

  const pending = result?.status === "pending";

  return (
    <Card>
      <CardHeader>
        <CardTitle>Test on sample</CardTitle>
        <CardDescription>
          Reads one of your own invoices with a version and shows the answer next to the current
          one. Nothing is saved.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {samples?.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            You have no invoices yet. Upload one to test on.
          </p>
        ) : (
          <div className="flex flex-wrap items-end gap-2">
            <div className="flex min-w-64 flex-1 flex-col gap-1">
              <Label htmlFor="test-sample">Invoice</Label>
              <NativeSelect
                id="test-sample"
                value={documentId}
                onChange={(e) => setDocumentId(e.target.value)}
              >
                {samples?.map((s) => (
                  <option key={s.documentId} value={s.documentId}>
                    {sampleLabel(s)}
                  </option>
                ))}
              </NativeSelect>
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="test-version">Version</Label>
              <NativeSelect
                id="test-version"
                value={version ?? ""}
                onChange={(e) => onVersion(Number(e.target.value))}
              >
                {versions.map((v) => (
                  <option key={v.version} value={v.version}>
                    v{v.version}
                    {v.isActive ? " (active)" : ""}
                  </option>
                ))}
              </NativeSelect>
            </div>
            <Button
              onClick={() => void run()}
              disabled={pending || !documentId || version === null}
            >
              {pending ? (
                <Loader2 aria-hidden className="animate-spin" />
              ) : (
                <FlaskConical aria-hidden />
              )}
              {pending ? "Reading…" : "Run test"}
            </Button>
          </div>
        )}
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {result?.status === "failed" && (
          <p role="alert" className="text-sm text-destructive">
            The test failed ({result.error}).
          </p>
        )}
        {result?.status === "done" && <TestOutput result={result} />}
      </CardContent>
    </Card>
  );
}

function TestOutput({ result }: { result: Extract<TestResult, { status: "done" }> }) {
  const changes = changedFields(result.current, result.output);
  return (
    <div className="flex flex-col gap-3" data-testid="test-output">
      <p className="text-sm" role="status">
        v{result.version}:{" "}
        {result.validationPassed === false
          ? `fails the checks on ${result.failedFields.join(", ")}`
          : "passes the checks"}
        {result.repaired ? " (after one repair)" : ""}. {changes.length} field
        {changes.length === 1 ? "" : "s"} differ from the current answer
        {result.currentPromptVersion ? ` (${result.currentPromptVersion})` : ""}.
      </p>
      {changes.length > 0 && (
        <div className="overflow-x-auto rounded-xl border">
          <table className="w-full text-sm">
            <thead className="bg-muted/50 text-left">
              <tr>
                <th className="px-3 py-2 font-medium">Field</th>
                <th className="px-3 py-2 font-medium">Current</th>
                <th className="px-3 py-2 font-medium">v{result.version}</th>
              </tr>
            </thead>
            <tbody>
              {changes.map((c) => (
                <tr key={c.path} className="border-t">
                  <td className="px-3 py-2 font-mono text-xs">{c.path}</td>
                  <td className="px-3 py-2">{showValue(c.before)}</td>
                  <td className="px-3 py-2 font-medium">{showValue(c.after)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <details>
        <summary className="cursor-pointer text-sm">Full answers side by side</summary>
        <div className="mt-2 grid gap-3 md:grid-cols-2">
          <Pre label="Current answer">{result.current ? json(result.current) : "None"}</Pre>
          <Pre label="Test answer">{json(result.output)}</Pre>
        </div>
      </details>
    </div>
  );
}

function AliasesCard({
  detail,
  busy,
  onAdd,
  onRemove,
}: {
  detail: TypeDetail;
  busy: boolean;
  onAdd: (alias: string) => Promise<boolean>;
  onRemove: (id: string, alias: string) => void;
}) {
  const [alias, setAlias] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!alias.trim()) return;
    if (await onAdd(alias)) setAlias("");
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Aliases</CardTitle>
        <CardDescription>
          Other names this merchant goes by. Matched ignoring case and punctuation.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <ul className="flex flex-wrap gap-2">
          {detail.aliases.map((a) => (
            <li
              key={a.id}
              className="flex items-center gap-1 rounded-full border py-0.5 pr-1 pl-3 text-sm"
            >
              {a.alias}
              <button
                type="button"
                aria-label={`Remove ${a.alias}`}
                disabled={busy}
                onClick={() => onRemove(a.id, a.alias)}
                className="rounded-full p-0.5 hover:bg-muted"
              >
                <X aria-hidden className="size-3.5" />
              </button>
            </li>
          ))}
          {detail.aliases.length === 0 && (
            <li className="text-sm text-muted-foreground">No aliases.</li>
          )}
        </ul>
        <form className="flex gap-2" onSubmit={(e) => void submit(e)}>
          <Label htmlFor="new-alias" className="sr-only">
            New alias
          </Label>
          <Input
            id="new-alias"
            value={alias}
            maxLength={255}
            placeholder="e.g. Amazon UAE"
            onChange={(e) => setAlias(e.target.value)}
            className="max-w-64"
          />
          <Button type="submit" variant="outline" disabled={busy || !alias.trim()}>
            <Plus aria-hidden />
            Add
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
