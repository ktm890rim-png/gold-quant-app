import { useEffect, useId, useRef, type CSSProperties, type ReactNode } from 'react';

export interface ConfirmDialogProps {
  isOpen: boolean;
  title: ReactNode;
  body: ReactNode;
  confirmLabel: string;
  cancelLabel: string;
  variant?: 'default' | 'danger';
  onConfirm: () => void;
  onCancel: () => void;
}

/** A controlled, keyboard-accessible confirmation modal. */
export function ConfirmDialog({
  isOpen,
  title,
  body,
  confirmLabel,
  cancelLabel,
  variant = 'default',
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelButtonRef = useRef<HTMLButtonElement>(null);
  const id = useId();

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!isOpen || !dialog) return;

    const previouslyFocused = document.activeElement;
    dialog.showModal();
    cancelButtonRef.current?.focus();

    return () => {
      if (dialog.open) dialog.close();
      if (previouslyFocused instanceof HTMLElement && previouslyFocused.isConnected) {
        previouslyFocused.focus();
      }
    };
  }, [isOpen]);

  if (!isOpen) return null;

  const titleId = `confirm-title-${id}`;
  const bodyId = `confirm-body-${id}`;

  const dialogStyle: CSSProperties = {
    width: 'min(440px, calc(100vw - 32px))',
    maxWidth: 'calc(100vw - 32px)',
    padding: 20,
    border: '1px solid var(--border-strong)',
    borderRadius: 14,
    background: 'var(--surface)',
    color: 'var(--text)',
    boxShadow: '0 24px 80px rgba(0, 0, 0, 0.45)',
  };

  return (
    <dialog
      ref={dialogRef}
      className="gq-confirm-dialog"
      role={variant === 'danger' ? 'alertdialog' : 'dialog'}
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={bodyId}
      onCancel={(event) => {
        event.preventDefault();
        onCancel();
      }}
      onClick={(event) => {
        const dialog = dialogRef.current;
        if (!dialog || event.target !== dialog || event.detail === 0) return;
        const bounds = dialog.getBoundingClientRect();
        const outside =
          event.clientX < bounds.left ||
          event.clientX > bounds.right ||
          event.clientY < bounds.top ||
          event.clientY > bounds.bottom;
        if (outside) onCancel();
      }}
      style={dialogStyle}
    >
      <style>{`
        .gq-confirm-dialog::backdrop { background: rgba(0, 0, 0, 0.65); }
        .gq-confirm-dialog button:focus-visible {
          outline: 2px solid var(--accent);
          outline-offset: 3px;
        }
      `}</style>
      <h2 id={titleId} style={{ margin: '0 0 8px', color: 'var(--text-strong)', fontSize: 18 }}>
        {title}
      </h2>
      <div id={bodyId} style={{ color: 'var(--muted)', lineHeight: 1.6 }}>
        {body}
      </div>
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 20 }}>
        <button ref={cancelButtonRef} type="button" className="btn" onClick={onCancel}>
          {cancelLabel}
        </button>
        <button
          type="button"
          className={variant === 'danger' ? 'btn' : 'btn btn-primary'}
          onClick={onConfirm}
          style={
            variant === 'danger'
              ? { background: 'var(--red)', borderColor: 'var(--red)', color: '#fff' }
              : undefined
          }
        >
          {confirmLabel}
        </button>
      </div>
    </dialog>
  );
}

export default ConfirmDialog;
