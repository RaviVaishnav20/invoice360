"use client";

import { useState, type Dispatch, type SetStateAction } from "react";

import { callApi } from "@/lib/api";
import {
  SENDER_RULES_PATH,
  applyDecision,
  applyTicks,
  batches,
  emailCount,
  importFailed,
  parseBroughtBack,
  parseSenderRuleSet,
  senderOf,
  senderRulePath,
  tickBatches,
  type DecisionAction,
  type Email,
  type Row,
  type SenderRuleKind,
  type TickChange,
} from "@/lib/mail-review";

export type Notice = { text: string; undo?: () => Promise<void> };

/** Where a list's ticks and decisions go: a search's (S-31.4, S-31.5) or sync's (S-32.3). */
export type ReviewPaths = { ticks: string; decisions: string };

/**
 * What the review lists do with their emails: tick, process, skip and bring back, and sender
 * rules, each saved through the API with the list updated at once. `reload` shows what was saved
 * when the API refuses.
 */
export function useReviewActions({
  paths,
  emails,
  setEmails,
  setError,
  reload,
}: {
  paths: ReviewPaths | null;
  emails: readonly Email[];
  setEmails: Dispatch<SetStateAction<Email[]>>;
  setError: (message: string | null) => void;
  reload: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);

  const changeTicks = async (change: TickChange) => {
    if (!paths || change.ticked.length + change.unticked.length === 0) return;
    setError(null);
    setEmails((current) => applyTicks(current, change));
    for (const batch of tickBatches(change)) {
      const result = await callApi<unknown>("PUT", paths.ticks, batch);
      if (!result.ok) {
        setError(result.message);
        await reload(); // show what was saved
        return;
      }
    }
  };

  /** Process, skip or bring back `ids`; false (with the error shown) when the API refused. */
  const decideEmails = async (action: DecisionAction, ids: string[]): Promise<boolean> => {
    if (!paths || ids.length === 0) return false;
    setError(null);
    setBusy(true);
    try {
      for (const batch of batches(ids)) {
        const result = await callApi<unknown>("POST", paths.decisions, { action, ids: batch });
        if (!result.ok) {
          setError(result.message);
          await reload();
          return false;
        }
      }
      setEmails((current) => applyDecision(current, ids, action));
      return true;
    } finally {
      setBusy(false);
    }
  };

  const processSelected = async (ids: string[]) => {
    if (await decideEmails("process", ids)) {
      setNotice({ text: `${emailCount(ids.length)} queued for processing.` });
    }
  };

  const skipRest = async (ids: string[]) => {
    if (await decideEmails("skip", ids)) {
      setNotice({
        text: `Skipped ${emailCount(ids.length)}.`,
        undo: async () => {
          if (await decideEmails("unskip", ids)) setNotice(null);
        },
      });
    }
  };

  /** REVIEW H3: import again the row's emails whose import failed. */
  const retry = async (row: Row) => {
    const ids = [row.lead, ...row.others].filter(importFailed).map((e) => e.id);
    if (await decideEmails("process", ids)) setNotice({ text: "Trying again." });
  };

  const bringBack = async (row: Row) => {
    const ids = [row.lead, ...row.others].filter((e) => e.decision === "skipped").map((e) => e.id);
    if (await decideEmails("unskip", ids)) setNotice(null);
  };

  const setRule = async (email: Email, rule: SenderRuleKind) => {
    const sender = senderOf(email);
    if (!sender) return;
    setError(null);
    setBusy(true);
    const result = await callApi<unknown>("PUT", SENDER_RULES_PATH, { sender, rule });
    setBusy(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const saved = parseSenderRuleSet(result.data);
    const listed = new Set(emails.map((e) => e.id));
    const here = saved.changed.filter((id) => listed.has(id));
    if (rule === "always_skip") {
      setEmails((current) => applyDecision(current, here, "skip", "sender_rule"));
    } else {
      setEmails((current) => applyTicks(current, { ticked: here, unticked: [] }));
    }
    setNotice({
      text:
        rule === "always_skip"
          ? `Emails from ${sender} will always be skipped.`
          : `Emails from ${sender} will always be selected. New ones are processed automatically.`,
      undo: async () => {
        const removed = await callApi<unknown>("DELETE", senderRulePath(saved.rule.id));
        if (!removed.ok) {
          setError(removed.message);
          return;
        }
        setNotice(null);
        if (rule === "always_skip") {
          const back = parseBroughtBack(removed.data);
          setEmails((current) => applyDecision(current, back, "unskip"));
        } else {
          await changeTicks({ ticked: [], unticked: here });
        }
      },
    });
  };

  return {
    busy,
    notice,
    setNotice,
    changeTicks,
    decideEmails,
    processSelected,
    skipRest,
    bringBack,
    retry,
    setRule,
  };
}
