import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react';

export type ToastVariant = 'success' | 'error' | 'info';

interface ToastItem {
  id: string;
  message: string;
  variant: ToastVariant;
}

export interface ToastApi {
  addToast: (message: string, variant?: ToastVariant, durationMs?: number) => string;
  success: (message: string, durationMs?: number) => string;
  error: (message: string, durationMs?: number) => string;
  info: (message: string, durationMs?: number) => string;
  dismiss: (id: string) => void;
  dismissAll: () => void;
}

interface ToastProviderProps {
  children: ReactNode;
  durationMs?: number;
}

const ToastContext = createContext<ToastApi | null>(null);

const viewportStyle: CSSProperties = {
  position: 'fixed',
  insetBlockStart: 'calc(12px + var(--safe-top, 0px))',
  insetInlineEnd: 'calc(12px + var(--safe-right, 0px))',
  zIndex: 1100,
  display: 'grid',
  gap: 10,
  width: 'min(360px, calc(100vw - 24px))',
  pointerEvents: 'none',
};

const variantStyle: Record<ToastVariant, { accent: string; icon: string }> = {
  success: { accent: 'var(--green)', icon: '✓' },
  error: { accent: 'var(--red)', icon: '!' },
  info: { accent: 'var(--accent)', icon: 'i' },
};

/** Provides app-wide transient notifications without a third-party package. */
export function ToastProvider({ children, durationMs = 4000 }: ToastProviderProps) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextId = useRef(0);
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());

  const dismiss = useCallback((id: string) => {
    const timer = timers.current.get(id);
    if (timer !== undefined) clearTimeout(timer);
    timers.current.delete(id);
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const dismissAll = useCallback(() => {
    for (const timer of timers.current.values()) clearTimeout(timer);
    timers.current.clear();
    setToasts([]);
  }, []);

  const addToast = useCallback(
    (message: string, variant: ToastVariant = 'info', toastDurationMs = durationMs) => {
      const id = `toast-${++nextId.current}`;
      setToasts((current) => [...current, { id, message, variant }]);

      if (toastDurationMs > 0) {
        const timer = setTimeout(() => {
          timers.current.delete(id);
          setToasts((current) => current.filter((toast) => toast.id !== id));
        }, toastDurationMs);
        timers.current.set(id, timer);
      }

      return id;
    },
    [durationMs],
  );

  const success = useCallback(
    (message: string, toastDurationMs?: number) => addToast(message, 'success', toastDurationMs),
    [addToast],
  );
  const error = useCallback(
    (message: string, toastDurationMs?: number) => addToast(message, 'error', toastDurationMs),
    [addToast],
  );
  const info = useCallback(
    (message: string, toastDurationMs?: number) => addToast(message, 'info', toastDurationMs),
    [addToast],
  );

  useEffect(
    () => () => {
      for (const timer of timers.current.values()) clearTimeout(timer);
      timers.current.clear();
    },
    [],
  );

  const api = useMemo<ToastApi>(
    () => ({ addToast, success, error, info, dismiss, dismissAll }),
    [addToast, success, error, info, dismiss, dismissAll],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div aria-label="Notifications" role="region" style={viewportStyle}>
        {toasts.map((toast) => {
          const appearance = variantStyle[toast.variant];
          return (
            <div
              key={toast.id}
              role={toast.variant === 'error' ? 'alert' : 'status'}
              aria-atomic="true"
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                padding: '12px 14px',
                border: '1px solid var(--border-strong)',
                borderInlineStart: `3px solid ${appearance.accent}`,
                borderRadius: 10,
                background: 'var(--surface)',
                color: 'var(--text)',
                boxShadow: '0 12px 32px rgba(0, 0, 0, 0.32)',
                pointerEvents: 'auto',
              }}
            >
              <span
                aria-hidden="true"
                style={{
                  display: 'grid',
                  placeItems: 'center',
                  flex: '0 0 22px',
                  width: 22,
                  height: 22,
                  borderRadius: '50%',
                  background: 'var(--accent-soft)',
                  color: appearance.accent,
                  fontWeight: 800,
                }}
              >
                {appearance.icon}
              </span>
              <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>{toast.message}</span>
              <button
                type="button"
                className="btn"
                aria-label="Dismiss notification"
                onClick={() => dismiss(toast.id)}
                style={{ minHeight: 30, padding: '2px 8px', color: 'var(--accent)' }}
              >
                ×
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const toast = useContext(ToastContext);
  if (!toast) throw new Error('useToast must be used within a ToastProvider.');
  return toast;
}
