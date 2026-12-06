// One visibility/media subscription shared by the desk's CSS and frame loops.
const listeners = new Set<() => void>();
let query: MediaQueryList | undefined;
export const getMotionAllowed = () => typeof document !== 'undefined' && !document.hidden &&
  !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
function notifyMotion() {
  document.documentElement.dataset.deskMotion = String(getMotionAllowed());
  listeners.forEach(notify => notify());
}
export function subscribeMotion(listener: () => void) {
  listeners.add(listener);
  if (listeners.size === 1) {
    query = window.matchMedia('(prefers-reduced-motion: reduce)');
    document.addEventListener('visibilitychange', notifyMotion);
    query.addEventListener('change', notifyMotion);
  }
  document.documentElement.dataset.deskMotion = String(getMotionAllowed());
  return () => {
    listeners.delete(listener);
    if (!listeners.size) {
      document.removeEventListener('visibilitychange', notifyMotion);
      query?.removeEventListener('change', notifyMotion);
    }
  };
}
