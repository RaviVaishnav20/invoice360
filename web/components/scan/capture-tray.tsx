"use client";

import {
  closestCenter,
  DndContext,
  KeyboardSensor,
  PointerSensor,
  TouchSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
} from "@dnd-kit/core";
import {
  horizontalListSortingStrategy,
  SortableContext,
  sortableKeyboardCoordinates,
  useSortable,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { Check, Plus, RotateCcw, X } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { OVERLAP_HINT, type CapturedPage } from "@/lib/capture";

/**
 * The photos of one invoice taken so far (S-16.3): a strip of thumbnails to reorder by dragging
 * and to delete, with Add page, Retake (the picked page, or else the last) and Done.
 */
export function CaptureTray({
  pages,
  selectedId,
  busy,
  error,
  onSelect,
  onMove,
  onDelete,
  onAddPage,
  onRetake,
  onDone,
}: {
  pages: readonly CapturedPage[];
  selectedId: string | null;
  busy: boolean;
  error: string | null;
  onSelect: (id: string) => void;
  onMove: (id: string, overId: string) => void;
  onDelete: (id: string) => void;
  onAddPage: () => void;
  onRetake: () => void;
  onDone: () => void;
}) {
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } }),
    // A short press before a drag, so the strip still scrolls sideways under a finger.
    useSensor(TouchSensor, { activationConstraint: { delay: 200, tolerance: 6 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );
  const target = pages.find((p) => p.id === selectedId) ?? pages.at(-1);
  const targetNo = target ? pages.indexOf(target) + 1 : 0;

  const dragged = ({ active, over }: DragEndEvent) => {
    if (over && active.id !== over.id) onMove(String(active.id), String(over.id));
  };

  return (
    <section
      data-testid="capture-tray"
      aria-labelledby="capture-title"
      className="flex flex-col gap-3 rounded-2xl border p-3"
    >
      <div className="flex items-baseline justify-between gap-2">
        <h2 id="capture-title" className="text-sm font-medium">
          {pages.length === 1 ? "1 page" : `${pages.length} pages`}
        </h2>
        <p className="text-xs text-muted-foreground">Hold and drag to reorder</p>
      </div>
      <p className="text-xs text-muted-foreground">{OVERLAP_HINT}</p>

      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={dragged}>
        <SortableContext items={pages.map((p) => p.id)} strategy={horizontalListSortingStrategy}>
          <ol
            aria-label="Pages"
            data-testid="capture-pages"
            className="flex gap-2 overflow-x-auto pb-1"
          >
            {pages.map((page, i) => (
              <Thumb
                key={page.id}
                page={page}
                number={i + 1}
                selected={page.id === target?.id}
                disabled={busy}
                onSelect={() => onSelect(page.id)}
                onDelete={() => onDelete(page.id)}
              />
            ))}
          </ol>
        </SortableContext>
      </DndContext>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      <div className="grid grid-cols-3 gap-2">
        <Button type="button" variant="outline" size="lg" disabled={busy} onClick={onAddPage}>
          <Plus aria-hidden />
          Add page
        </Button>
        <Button
          type="button"
          variant="outline"
          size="lg"
          disabled={busy || !target}
          onClick={onRetake}
          aria-label={targetNo ? `Retake page ${targetNo}` : "Retake"}
        >
          <RotateCcw aria-hidden />
          Retake
        </Button>
        <Button type="button" size="lg" disabled={busy || pages.length === 0} onClick={onDone}>
          <Check aria-hidden />
          Done
        </Button>
      </div>
    </section>
  );
}

function Thumb({
  page,
  number,
  selected,
  disabled,
  onSelect,
  onDelete,
}: {
  page: CapturedPage;
  number: number;
  selected: boolean;
  disabled: boolean;
  onSelect: () => void;
  onDelete: () => void;
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: page.id,
    disabled,
  });
  return (
    <li
      ref={setNodeRef}
      data-testid="capture-page"
      style={{ transform: CSS.Transform.toString(transform), transition }}
      className={cn("relative shrink-0 touch-manipulation", isDragging && "z-10 opacity-80")}
    >
      <button
        type="button"
        {...attributes}
        {...listeners}
        onClick={onSelect}
        aria-label={`Page ${number}`}
        aria-pressed={selected}
        className={cn(
          "block h-24 w-18 overflow-hidden rounded-lg border-2 bg-muted",
          selected ? "border-primary" : "border-transparent",
        )}
      >
        {/* A local blob URL of the photo just taken: next/image can't optimise it. */}
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={page.url} alt="" className="size-full object-cover" draggable={false} />
      </button>
      <span className="pointer-events-none absolute bottom-1 left-1 rounded bg-black/60 px-1 text-[10px] text-white">
        {number}
      </span>
      <button
        type="button"
        disabled={disabled}
        onClick={onDelete}
        aria-label={`Delete page ${number}`}
        className="absolute -top-1.5 -right-1.5 flex size-6 items-center justify-center rounded-full border bg-background shadow-sm"
      >
        <X className="size-3.5" aria-hidden />
      </button>
    </li>
  );
}
