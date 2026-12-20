// Offering to install the app (S-16.2). Chrome and Edge on Android fire `beforeinstallprompt`;
// iPhones and iPads have no prompt, only Share → Add to Home Screen in Safari.

export const INSTALL_DISMISSED_KEY = "invoice360.install-dismissed";

/** The event Chrome fires when the app can be installed (not in the DOM typings). */
export type BeforeInstallPromptEvent = Event & {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
};

/** iPhone, iPod, or an iPad (which reports itself as a Mac with touch). */
export function isIos(userAgent: string, maxTouchPoints = 0): boolean {
  if (/iPhone|iPad|iPod/i.test(userAgent)) return true;
  return /Macintosh/i.test(userAgent) && maxTouchPoints > 1;
}

/** Whether the page runs as the installed app rather than in a browser tab. */
export function isStandalone(displayModeStandalone: boolean, iosStandalone?: boolean): boolean {
  return displayModeStandalone || iosStandalone === true;
}

export type InstallOffer = "prompt" | "ios" | null;

/** What to offer: Chrome's prompt, the iOS steps, or nothing. */
export function installOffer(state: {
  standalone: boolean;
  dismissed: boolean;
  canPrompt: boolean;
  ios: boolean;
}): InstallOffer {
  if (state.standalone || state.dismissed) return null;
  if (state.canPrompt) return "prompt";
  if (state.ios) return "ios";
  return null;
}
