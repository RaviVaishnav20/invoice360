import { tabByHref } from "@/lib/nav";

/** Placeholder for a tab that a later milestone builds. */
export function ComingSoon({ href }: { href: string }) {
  const tab = tabByHref(href);
  return (
    <div className="flex flex-col gap-1">
      <h1 className="text-xl font-semibold">{tab.label}</h1>
      <div className="mt-4 flex flex-col items-center gap-2 rounded-xl border border-dashed p-10 text-center">
        <tab.icon className="size-8 text-muted-foreground" aria-hidden />
        <p className="text-sm text-muted-foreground">Coming in {tab.milestone}</p>
      </div>
    </div>
  );
}
