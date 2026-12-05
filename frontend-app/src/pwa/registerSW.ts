/**
 * registerSW.ts — Service Worker registration (package #37)
 *
 * Registers `/sw.js` (served from `public/sw.js`, copied verbatim to the
 * build root by Vite) once the page has loaded.
 *
 * Guarded on every side so it can never break the app:
 *  - no-op when `navigator.serviceWorker` is unsupported (old browsers,
 *    some in-app webviews);
 *  - no-op in non-secure contexts (SW requires HTTPS or localhost);
 *  - no-op during Vite dev unless `VITE_ENABLE_SW_DEV=1` is set, because
 *    a cache-first worker fights HMR and serves stale modules;
 *  - registration failures are logged, never thrown.
 *
 * Update flow: when a new worker is installed while an old one controls
 * the page, we dispatch a `sw-update-available` CustomEvent on `window`
 * (and call the optional `onUpdate` callback) instead of force-reloading
 * mid-session — reloading a trading dashboard unprompted could interrupt
 * the user while they are reading positions or confirming an action.
 * Call `applySWUpdate()` from a UI banner to activate + reload on demand.
 */

export interface RegisterSWOptions {
  /** SW script URL. Defaults to "/sw.js". */
  swUrl?: string;
  /** Called when a new SW version is waiting to activate. */
  onUpdate?: (registration: ServiceWorkerRegistration) => void;
  /** Called after the first successful registration. */
  onSuccess?: (registration: ServiceWorkerRegistration) => void;
  /** Called on registration failure (also console.warn'd). */
  onError?: (error: unknown) => void;
}

let waitingWorker: ServiceWorker | null = null;

/** True when this browser/context can run a service worker at all. */
export function isServiceWorkerSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    "serviceWorker" in navigator &&
    (window.isSecureContext ||
      window.location.hostname === "localhost" ||
      window.location.hostname === "127.0.0.1")
  );
}

function isDevMode(): boolean {
  try {
    const env = import.meta.env as Record<string, string | boolean | undefined>;
    if (env.VITE_ENABLE_SW_DEV === "1" || env.VITE_ENABLE_SW_DEV === true) {
      return false;
    }
    return Boolean(env.DEV);
  } catch {
    return false;
  }
}

/**
 * Register the service worker. Safe to call multiple times — the browser
 * dedupes registrations for the same script URL. Returns the registration
 * or null when unsupported / disabled / failed.
 */
export async function registerSW(
  options: RegisterSWOptions = {},
): Promise<ServiceWorkerRegistration | null> {
  if (!isServiceWorkerSupported()) return null;
  if (isDevMode()) {
    // eslint-disable-next-line no-console
    console.info(
      "[pwa] service worker disabled in dev (set VITE_ENABLE_SW_DEV=1 to enable)",
    );
    return null;
  }

  const swUrl = options.swUrl ?? "/sw.js";

  try {
    const registration = await navigator.serviceWorker.register(swUrl, {
      scope: "/",
    });

    if (registration.waiting && navigator.serviceWorker.controller) {
      waitingWorker = registration.waiting;
      notifyUpdate(options, registration);
    }

    registration.addEventListener("updatefound", () => {
      const installing = registration.installing;
      if (!installing) return;
      installing.addEventListener("statechange", () => {
        if (
          installing.state === "installed" &&
          navigator.serviceWorker.controller
        ) {
          waitingWorker = installing;
          notifyUpdate(options, registration);
        }
      });
    });

    options.onSuccess?.(registration);
    return registration;
  } catch (err) {
    // eslint-disable-next-line no-console
    console.warn("[pwa] service worker registration failed", err);
    options.onError?.(err);
    return null;
  }
}

function notifyUpdate(
  options: RegisterSWOptions,
  registration: ServiceWorkerRegistration,
): void {
  options.onUpdate?.(registration);
  try {
    window.dispatchEvent(
      new CustomEvent("sw-update-available", { detail: { registration } }),
    );
  } catch {
    /* CustomEvent unsupported in very old webviews — callback already ran. */
  }
}

/**
 * Activate a waiting worker and reload once it takes control.
 * Intended to be wired to an explicit "刷新更新" button/banner click —
 * never called automatically (see header note).
 */
export function applySWUpdate(): void {
  if (!waitingWorker) {
    window.location.reload();
    return;
  }
  let reloaded = false;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (reloaded) return;
    reloaded = true;
    window.location.reload();
  });
  waitingWorker.postMessage({ type: "SKIP_WAITING" });
}

/**
 * Convenience entry point: register on window `load` so SW work never
 * competes with first paint / first API calls. This is what `main.tsx`
 * should call: `registerServiceWorkerOnLoad()`.
 */
export function registerServiceWorkerOnLoad(
  options: RegisterSWOptions = {},
): void {
  if (!isServiceWorkerSupported()) return;
  if (document.readyState === "complete") {
    void registerSW(options);
    return;
  }
  window.addEventListener(
    "load",
    () => {
      void registerSW(options);
    },
    { once: true },
  );
}

export default registerServiceWorkerOnLoad;
