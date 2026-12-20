"use client";

import { useState } from "react";
import { Share, Smartphone } from "lucide-react";

import { useInstallPrompt } from "@/components/shell/service-worker";
import { Button } from "@/components/ui/button";
import { INSTALL_DISMISSED_KEY, installOffer, isIos, isStandalone } from "@/lib/install";
import { useHydrated } from "@/lib/use-hydrated";

type Device = { standalone: boolean; ios: boolean; dismissed: boolean };

function readDevice(): Device {
  const nav = navigator as Navigator & { standalone?: boolean };
  let dismissed = false;
  try {
    dismissed = localStorage.getItem(INSTALL_DISMISSED_KEY) === "1";
  } catch {
    // Storage can be off (private mode); then the card shows until installed.
  }
  return {
    standalone: isStandalone(
      window.matchMedia("(display-mode: standalone)").matches,
      nav.standalone,
    ),
    ios: isIos(navigator.userAgent, navigator.maxTouchPoints),
    dismissed,
  };
}

/** A card offering to put the app on the home screen, until it is installed or dismissed. */
export function InstallPrompt() {
  const { prompt, clear } = useInstallPrompt();
  const hydrated = useHydrated();
  const [dismissedNow, setDismissedNow] = useState(false);
  // Browser-only facts, read after hydration so the server and first render agree.
  if (!hydrated) return null;
  const device = readDevice();
  const offer = installOffer({
    ...device,
    dismissed: device.dismissed || dismissedNow,
    canPrompt: prompt !== null,
  });
  if (!offer) return null;

  function dismiss() {
    try {
      localStorage.setItem(INSTALL_DISMISSED_KEY, "1");
    } catch {
      // Hidden for this visit only.
    }
    setDismissedNow(true);
  }

  async function install() {
    if (!prompt) return;
    await prompt.prompt();
    await prompt.userChoice.catch(() => undefined);
    clear(); // a prompt can be used once
  }

  return (
    <section
      data-testid="install-prompt"
      aria-label="Install the app"
      className="flex items-start gap-3 rounded-xl border bg-muted/40 p-3"
    >
      <Smartphone className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden />
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <p className="text-sm font-medium">Add Invoice 360 to your home screen</p>
        {offer === "ios" ? (
          <p className="text-xs text-muted-foreground">
            Tap <Share className="inline size-3.5 align-text-bottom" aria-label="Share" />, then{" "}
            <span className="font-medium text-foreground">Add to Home Screen</span>.
          </p>
        ) : (
          <p className="text-xs text-muted-foreground">Open it like an app and scan in one tap.</p>
        )}
        <div className="flex gap-2">
          {offer === "prompt" && (
            <Button type="button" size="sm" onClick={() => void install()}>
              Install app
            </Button>
          )}
          <Button type="button" size="sm" variant="ghost" onClick={dismiss}>
            Not now
          </Button>
        </div>
      </div>
    </section>
  );
}
