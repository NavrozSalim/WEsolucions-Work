import { useEffect, useState } from 'react';
import Modal from './Modal';
import Button from './Button';

export default function ConfirmModal({ open, onClose, onCancel, onConfirm, title, message, confirmLabel = 'Confirm', cancelLabel = 'Cancel', variant = 'danger', loading = false, children = null, requireText = '' }) {
    const [typed, setTyped] = useState('');
    // The typed-name box starts empty every time the dialog opens.
    useEffect(() => { if (open) setTyped(''); }, [open]);
    const needsText = Boolean(requireText);
    const textOk = !needsText || typed.trim().toLowerCase() === String(requireText).trim().toLowerCase();
    const handleClose = onCancel || onClose;
    return (
        <Modal open={open} onClose={handleClose} title={title}>
            <div className="space-y-4">
                <p className="text-slate-600 dark:text-slate-400 text-sm">{message}</p>
                {children}
                {needsText && (
                    <label className="block text-sm text-slate-600 dark:text-slate-400">
                        Type <strong className="text-slate-900 dark:text-slate-100">{requireText}</strong> to confirm
                        <input
                            type="text"
                            value={typed}
                            onChange={(e) => setTyped(e.target.value)}
                            autoFocus
                            className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                        />
                    </label>
                )}
                <div className="flex gap-2 justify-end">
                    <Button variant="secondary" onClick={handleClose} disabled={loading}>
                        {cancelLabel}
                    </Button>
                    <Button variant={variant} onClick={onConfirm} disabled={loading || !textOk}>
                        {loading ? '...' : confirmLabel}
                    </Button>
                </div>
            </div>
        </Modal>
    );
}
