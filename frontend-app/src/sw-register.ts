/**
 * main.tsx integration (one line):
 * import { registerServiceWorker } from './sw-register'; void registerServiceWorker();
 *
 * Pass onUpdateAvailable to show an update banner. The worker activates itself;
 * this helper never reloads a trading session automatically.
 */
export interface ServiceWorkerOptions {
  onUpdateAvailable?: (registration: ServiceWorkerRegistration) => void;
  onError?: (error: unknown) => void;
}

/** Register only in a production build and a supported, secure browser. */
export async function registerServiceWorker(
  options: ServiceWorkerOptions = {},
): Promise<ServiceWorkerRegistration | null> {
  if (
    !import.meta.env.PROD ||
    typeof window === 'undefined' ||
    typeof navigator === 'undefined' ||
    !window.isSecureContext ||
    !('serviceWorker' in navigator)
  ) {
    return null;
  }

  let registration: ServiceWorkerRegistration;
  try {
    registration = await navigator.serviceWorker.register('/sw.js', {
      scope: '/',
      updateViaCache: 'none',
    });
  } catch (error) {
    options.onError?.(error);
    return null;
  }

  const notified = new WeakSet<ServiceWorker>();
  const notify = (worker: ServiceWorker): void => {
    if (!navigator.serviceWorker.controller || notified.has(worker)) return;
    notified.add(worker);
    options.onUpdateAvailable?.(registration);
  };

  const watchInstalling = (): void => {
    const worker = registration.installing;
    if (!worker) return;
    const checkState = (): void => {
      if (worker.state === 'installed') notify(worker);
    };
    worker.addEventListener('statechange', checkState);
    checkState();
  };

  registration.addEventListener('updatefound', watchInstalling);
  if (registration.waiting) notify(registration.waiting);
  watchInstalling();
  return registration;
}
