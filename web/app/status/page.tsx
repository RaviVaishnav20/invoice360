import { Suspense } from "react";
import { connection } from "next/server";
import { CheckCircle2, XCircle, Loader2 } from "lucide-react";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { fetchHealth, type CheckStatus } from "@/lib/health";

const API_URL = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

const CHECKS = [
  { key: "api", label: "API" },
  { key: "db", label: "Database" },
  { key: "redis", label: "Redis" },
] as const;

function CheckRow({ label, status }: { label: string; status: CheckStatus | "loading" }) {
  return (
    <li className="flex items-center justify-between rounded-lg border surface-card px-4 py-4">
      <span className="font-semibold">{label}</span>
      {status === "loading" ? (
        <span className="flex items-center gap-2 text-muted-foreground">
          <Loader2 className="size-5 animate-spin" aria-hidden /> Checking
        </span>
      ) : status === "ok" ? (
        <span className="flex items-center gap-2 text-green-600" data-testid={`check-${label}`}>
          <CheckCircle2 className="size-5" aria-hidden /> OK
        </span>
      ) : (
        <span className="flex items-center gap-2 text-destructive" data-testid={`check-${label}`}>
          <XCircle className="size-5" aria-hidden /> Error
        </span>
      )}
    </li>
  );
}

async function HealthChecks() {
  await connection();
  const health = await fetchHealth(API_URL);
  return (
    <ul className="flex flex-col gap-row">
      {CHECKS.map((c) => (
        <CheckRow key={c.key} label={c.label} status={health[c.key]} />
      ))}
    </ul>
  );
}

function HealthChecksLoading() {
  return (
    <ul className="flex flex-col gap-row">
      {CHECKS.map((c) => (
        <CheckRow key={c.key} label={c.label} status="loading" />
      ))}
    </ul>
  );
}

export default function StatusPage() {
  return (
    <main className="flex flex-1 items-center justify-center p-6">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle>Invoice 360</CardTitle>
          <CardDescription>System status</CardDescription>
        </CardHeader>
        <CardContent>
          <Suspense fallback={<HealthChecksLoading />}>
            <HealthChecks />
          </Suspense>
        </CardContent>
      </Card>
    </main>
  );
}
