"use client";

import { useId, useState } from "react";

import { NativeSelect } from "@/components/ui/native-select";
import {
  KIND_CHOICES,
  parseKindChoice,
  rememberKind,
  rememberedKind,
  type KindChoice,
} from "@/lib/upload-kind";
import { useHydrated } from "@/lib/use-hydrated";

const store = (): Storage | null => (typeof window === "undefined" ? null : window.localStorage);

/** The "What is it?" choice for the next upload (S-34.21): the last one made on this device, or
 * "Detect automatically". Picking one remembers it. */
export function useKindChoice(): [KindChoice, (choice: KindChoice) => void] {
  const hydrated = useHydrated();
  const [picked, setPicked] = useState<KindChoice | null>(null);
  const choice = picked ?? (hydrated ? rememberedKind(store()) : "auto");
  const pick = (next: KindChoice) => {
    setPicked(next);
    rememberKind(store(), next);
  };
  return [choice, pick];
}

/** "What is it?": what the files of the next upload are, for the whole batch (S-34.21). */
export function KindPicker({
  value,
  onChange,
  disabled = false,
}: {
  value: KindChoice;
  onChange: (choice: KindChoice) => void;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-2">
      <label htmlFor={id} className="text-sm font-semibold">
        What is it?
      </label>
      <NativeSelect
        id={id}
        data-testid="upload-kind"
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(parseKindChoice(e.target.value))}
        className="sm:w-64"
      >
        {KIND_CHOICES.map((c) => (
          <option key={c.value} value={c.value}>
            {c.label}
          </option>
        ))}
      </NativeSelect>
    </div>
  );
}
