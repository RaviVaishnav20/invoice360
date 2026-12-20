// Live document status changes from `GET /events` (server-sent events, S-5.1).

export type StatusEvent = {
  documentId: string;
  /** The document's batch; null for an older server or a change sent without it. */
  batchId: string | null;
  fromStatus: string | null;
  toStatus: string;
  at: string;
};

/** The `data` of one `status` event, or null if it doesn't fit. */
export function parseStatusEvent(data: string): StatusEvent | null {
  let body: unknown;
  try {
    body = JSON.parse(data);
  } catch {
    return null;
  }
  if (typeof body !== "object" || body === null) return null;
  const e = body as Record<string, unknown>;
  if (typeof e.document_id !== "string" || !e.document_id) return null;
  if (typeof e.to_status !== "string" || !e.to_status) return null;
  return {
    documentId: e.document_id,
    batchId: typeof e.batch_id === "string" && e.batch_id ? e.batch_id : null,
    fromStatus: typeof e.from_status === "string" ? e.from_status : null,
    toStatus: e.to_status,
    at: typeof e.at === "string" ? e.at : "",
  };
}

/**
 * `docs` with the event's document set to its new status. `known` is false when the document
 * isn't in the list (e.g., uploaded in another tab), so the caller can load the list again.
 */
export function applyStatusEvent<T extends { id: string; status: string }>(
  docs: T[],
  event: StatusEvent,
): { docs: T[]; known: boolean } {
  let known = false;
  const next = docs.map((doc) => {
    if (doc.id !== event.documentId) return doc;
    known = true;
    return doc.status === event.toStatus ? doc : { ...doc, status: event.toStatus };
  });
  return { docs: known ? next : docs, known };
}
