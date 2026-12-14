import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

/**
 * A button that opens a small menu of actions, in the same style as every other menu in the app.
 *
 * items: [{ label, onClick, icon?, meta?, disabled?, danger?, title? } | { divider: true } | { heading }]
 * trigger: the button content. triggerClassName styles the button. align: 'right' (default) or 'left'.
 */
export default function DropdownMenu({
    trigger,
    items = [],
    triggerClassName = '',
    align = 'right',
    disabled = false,
    title,
    'aria-label': ariaLabel,
    minWidth = 208,
}) {
    const [open, setOpen] = useState(false);
    const [pos, setPos] = useState(null);
    const btnRef = useRef(null);
    const menuRef = useRef(null);
    const uid = useId();

    const place = useCallback(() => {
        const r = btnRef.current?.getBoundingClientRect();
        if (!r) return;
        const height = menuRef.current?.offsetHeight || items.length * 36 + 12;
        const up = window.innerHeight - r.bottom < height + 12 && r.top > height + 12;
        const width = Math.max(minWidth, menuRef.current?.offsetWidth || 0);
        let left = align === 'left' ? r.left : r.right - width;
        left = Math.max(8, Math.min(left, window.innerWidth - width - 8));
        setPos({ left, top: up ? r.top - height - 6 : r.bottom + 6 });
    }, [align, items.length, minWidth]);

    useLayoutEffect(() => {
        if (open) place();
    }, [open, place]);

    useEffect(() => {
        if (!open) return undefined;
        const onDown = (e) => {
            if (btnRef.current?.contains(e.target) || menuRef.current?.contains(e.target)) return;
            setOpen(false);
        };
        const onKey = (e) => {
            if (e.key === 'Escape') {
                e.stopPropagation();
                setOpen(false);
                btnRef.current?.focus();
            }
        };
        const onScroll = (e) => {
            if (!menuRef.current?.contains(e.target)) place();
        };
        document.addEventListener('mousedown', onDown);
        document.addEventListener('keydown', onKey, true);
        window.addEventListener('resize', place);
        window.addEventListener('scroll', onScroll, true);
        return () => {
            document.removeEventListener('mousedown', onDown);
            document.removeEventListener('keydown', onKey, true);
            window.removeEventListener('resize', place);
            window.removeEventListener('scroll', onScroll, true);
        };
    }, [open, place]);

    return (
        <>
            <button
                ref={btnRef}
                type="button"
                disabled={disabled}
                title={title}
                aria-label={ariaLabel}
                aria-haspopup="menu"
                aria-expanded={open}
                aria-controls={open ? uid : undefined}
                onClick={() => setOpen((v) => !v)}
                className={triggerClassName}
            >
                {trigger}
            </button>
            {open && createPortal(
                <div
                    ref={menuRef}
                    id={uid}
                    role="menu"
                    style={{ position: 'fixed', left: pos?.left ?? -9999, top: pos?.top ?? -9999, minWidth, zIndex: 99999 }}
                    className="max-h-[70vh] overflow-y-auto rounded-xl border border-slate-200 bg-white p-1.5 text-left shadow-dropdown dark:border-slate-700 dark:bg-slate-800"
                >
                    {items.filter(Boolean).map((item, i) => {
                        if (item.divider) return <div key={`d${i}`} role="separator" className="my-1 border-t border-slate-100 dark:border-slate-700" />;
                        if (item.heading) return <div key={`h${i}`} className="px-3 pb-1 pt-1.5 text-xs font-medium text-slate-500 dark:text-slate-400">{item.heading}</div>;
                        return (
                            <button
                                key={`i${i}`}
                                type="button"
                                role="menuitem"
                                disabled={item.disabled}
                                title={item.title}
                                onClick={() => {
                                    setOpen(false);
                                    item.onClick?.();
                                }}
                                className={`flex w-full items-center gap-2.5 whitespace-nowrap rounded-lg px-3 py-2 text-left text-sm transition-colors hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:bg-transparent dark:hover:bg-slate-700 ${
                                    item.danger ? 'text-rose-600 dark:text-rose-400' : item.className || 'text-slate-700 dark:text-slate-200'
                                }`}
                            >
                                {item.icon && <span className="flex h-4 w-4 shrink-0 items-center justify-center">{item.icon}</span>}
                                <span className="min-w-0 flex-1 truncate">{item.label}</span>
                                {item.meta != null && <span className="shrink-0 text-xs text-slate-500 dark:text-slate-400">{item.meta}</span>}
                            </button>
                        );
                    })}
                </div>,
                document.body,
            )}
        </>
    );
}
