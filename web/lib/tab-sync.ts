// Telling the app's other open tabs that the session changed (S-36.10).
//
// "View as" lives in the session, so it applies to every tab at once; a tab that doesn't reload
// would go on showing (and caching) one user's data while its requests return another's.

/** The channel the app's tabs share, on this origin. */
export const TAB_CHANNEL = "invoice360-session";

/** `from`: the tab that sent it. A channel hears every other channel of the same name, the ones
 * in its own tab included, so a tab must skip what it sent itself. */
export type TabMessage = { type: "view-as"; from: string };

/** This tab (this page load). */
const THIS_TAB = Math.random().toString(36).slice(2) + Date.now().toString(36);

type Channel = Pick<BroadcastChannel, "postMessage" | "close"> & {
  onmessage: ((event: MessageEvent) => void) | null;
};

const openChannel = (): Channel | null =>
  typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel(TAB_CHANNEL);

/** Tell the other tabs that "view as" started or ended. */
export function announceViewAsChange(
  open: () => Channel | null = openChannel,
  tab: string = THIS_TAB,
): void {
  const channel = open();
  if (!channel) return;
  channel.postMessage({ type: "view-as", from: tab } satisfies TabMessage);
  channel.close();
}

/** Call `onChange` when another tab starts or ends "view as"; returns a function to stop. */
export function onViewAsChange(
  onChange: () => void,
  open: () => Channel | null = openChannel,
  tab: string = THIS_TAB,
): () => void {
  const channel = open();
  if (!channel) return () => {};
  channel.onmessage = (event) => {
    const data = event.data as Partial<TabMessage> | null;
    // The tab that changed it goes where it goes next by itself.
    if (data?.type === "view-as" && data.from !== tab) onChange();
  };
  return () => channel.close();
}
