"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { nextSortState, setSortParams, sortFromParams, type SortState } from "@/lib/sort";

/**
 * A table's sort kept in the page URL (S-34.13), so a reload or Back (S-34.10) shows the same
 * order. `prefix` keeps apart two sortable tables on one page. Returns the sort and the header
 * click that moves it on.
 */
export function useUrlSort<K extends string>(
  keys: readonly K[],
  prefix = "",
): [SortState<K>, (key: K) => void] {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const state = sortFromParams(new URLSearchParams(searchParams.toString()), keys, prefix);

  function sortBy(key: K) {
    const params = setSortParams(
      new URLSearchParams(searchParams.toString()),
      nextSortState(state, key),
      prefix,
    );
    const query = params.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  return [state, sortBy];
}
