import { Children, Fragment, isValidElement, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown } from 'lucide-react';

/**
 * Drop-in replacement for a native <select>. The open list of a native select is drawn by the
 * browser/OS (white, blue highlight) and cannot follow the app theme, so this draws its own.
 *
 * Same API as <select>: value, onChange(e) with e.target.value, disabled, className, title,
 * aria-label, name, and <option>/<optgroup> children. The className styles the closed box.
 * forceDark draws the open list in dark colours on pages that are always dark (landing, sign-in).
 */

const WIDTH_TOKEN = /^(?:[a-z0-9]+:)*(?:w-|min-w-|max-w-|flex-|shrink|grow|basis-|self-|col-span|order-)/;

function collect(children, out) {
    Children.forEach(children, (child) => {
        if (!isValidElement(child)) return;
        if (child.type === 'option') {
            const label = child.props.children;
            const value = child.props.value !== undefined ? child.props.value : typeof label === 'string' ? label : String(label ?? '');
            out.push({ kind: 'option', value: String(value), label, disabled: Boolean(child.props.disabled) });
        } else if (child.type === 'optgroup') {
            out.push({ kind: 'group', label: child.props.label });
            collect(child.props.children, out);
        } else if (child.type === Fragment) {
            collect(child.props.children, out);
        }
    });
    return out;
}

export default function ThemedSelect({
    value,
    onChange,
    children,
    className = '',
    disabled = false,
    name,
    id,
    title,
    forceDark = false,
    required, // eslint-disable-line no-unused-vars
    'aria-label': ariaLabel,
    ...rest
}) {
    const items = useMemo(() => collect(children, []), [children]);
    const options = items.filter((i) => i.kind === 'option');
    const current = options.find((o) => o.value === String(value ?? ''));
    const [open, setOpen] = useState(false);
    const [pos, setPos] = useState(null);
    const [active, setActive] = useState(-1);
    const btnRef = useRef(null);
    const menuRef = useRef(null);
    const uid = useId();

    const classes = String(className).split(/\s+/).filter(Boolean);
    const wrapClass = classes.filter((c) => WIDTH_TOKEN.test(c)).join(' ');
    const boxClass = classes.filter((c) => !WIDTH_TOKEN.test(c)).join(' ');

    const place = useCallback(() => {
        const el = btnRef.current;
        if (!el) return;
        const r = el.getBoundingClientRect();
        const wanted = Math.min(288, options.length * 36 + 16);
        const below = window.innerHeight - r.bottom;
        const up = below < wanted + 12 && r.top > below;
        setPos({
            left: Math.max(8, Math.min(r.left, window.innerWidth - Math.max(r.width, 180) - 8)),
            minWidth: Math.max(r.width, 180),
            top: up ? undefined : r.bottom + 6,
            bottom: up ? window.innerHeight - r.top + 6 : undefined,
            maxHeight: Math.max(120, Math.min(288, (up ? r.top : below) - 16)),
        });
    }, [options.length]);

    useLayoutEffect(() => {
        if (open) place();
    }, [open, place]);

    useEffect(() => {
        if (!open) return undefined;
        const onDown = (e) => {
            if (btnRef.current?.contains(e.target) || menuRef.current?.contains(e.target)) return;
            setOpen(false);
        };
        const onMove = (e) => {
            if (menuRef.current?.contains(e.target)) return;
            place();
        };
        document.addEventListener('mousedown', onDown);
        window.addEventListener('resize', place);
        window.addEventListener('scroll', onMove, true);
        return () => {
            document.removeEventListener('mousedown', onDown);
            window.removeEventListener('resize', place);
            window.removeEventListener('scroll', onMove, true);
        };
    }, [open, place]);

    // Keep the highlighted row in view while moving with the arrow keys.
    useEffect(() => {
        if (!open || active < 0) return;
        menuRef.current?.querySelector(`[data-idx="${active}"]`)?.scrollIntoView({ block: 'nearest' });
    }, [open, active]);

    const openMenu = () => {
        if (disabled) return;
        const idx = options.findIndex((o) => o.value === String(value ?? '') && !o.disabled);
        setActive(idx >= 0 ? idx : options.findIndex((o) => !o.disabled));
        setOpen(true);
    };

    const choose = (opt) => {
        if (!opt || opt.disabled) return;
        setOpen(false);
        btnRef.current?.focus();
        if (opt.value !== String(value ?? '')) {
            onChange?.({ target: { value: opt.value, name }, currentTarget: { value: opt.value, name } });
        }
    };

    const step = (dir) => {
        if (!options.length) return;
        let i = active;
        for (let n = 0; n < options.length; n += 1) {
            i = (i + dir + options.length) % options.length;
            if (!options[i].disabled) break;
        }
        setActive(i);
    };

    const onKeyDown = (e) => {
        if (disabled) return;
        if (!open) {
            if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key)) {
                e.preventDefault();
                openMenu();
            }
            return;
        }
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setOpen(false); }
        else if (e.key === 'ArrowDown') { e.preventDefault(); step(1); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); step(-1); }
        else if (e.key === 'Home') { e.preventDefault(); setActive(options.findIndex((o) => !o.disabled)); }
        else if (e.key === 'End') { e.preventDefault(); setActive(options.length - 1 - [...options].reverse().findIndex((o) => !o.disabled)); }
        else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(options[active]); }
        else if (e.key === 'Tab') setOpen(false);
    };

    let optIndex = -1;
    const listId = `${uid}-list`;

    return (
        <div className={`relative inline-block max-w-full ${wrapClass}`}>
            <button
                ref={btnRef}
                type="button"
                id={id}
                title={title}
                disabled={disabled}
                role="combobox"
                aria-haspopup="listbox"
                aria-expanded={open}
                aria-controls={open ? listId : undefined}
                aria-label={ariaLabel}
                data-name={name}
                onClick={() => (open ? setOpen(false) : openMenu())}
                onKeyDown={onKeyDown}
                className={`${boxClass} flex w-full items-center justify-between gap-2 text-left disabled:cursor-not-allowed disabled:opacity-60 cursor-pointer`}
                {...rest}
            >
                <span className="min-w-0 flex-1 truncate">{current ? current.label : ''}</span>
                <ChevronDown className={`h-4 w-4 shrink-0 text-slate-400 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
            </button>
            {open && pos && createPortal(
                <div className={forceDark ? 'dark' : undefined}>
                <div
                    ref={menuRef}
                    id={listId}
                    role="listbox"
                    style={{ position: 'fixed', left: pos.left, top: pos.top, bottom: pos.bottom, minWidth: pos.minWidth, maxHeight: pos.maxHeight }}
                    className="z-[80] overflow-y-auto rounded-xl border border-slate-200 bg-white p-1.5 text-left shadow-dropdown dark:border-slate-700 dark:bg-slate-800"
                >
                    {items.map((it, k) => {
                        if (it.kind === 'group') {
                            return (
                                <div key={`g-${k}`} className="px-3 pb-1 pt-2 text-xs font-medium text-slate-500 dark:text-slate-400">
                                    {it.label}
                                </div>
                            );
                        }
                        optIndex += 1;
                        const idx = optIndex;
                        const selected = current && current.value === it.value;
                        const isActive = idx === active;
                        return (
                            <div
                                key={`o-${k}-${it.value}`}
                                role="option"
                                aria-selected={Boolean(selected)}
                                aria-disabled={it.disabled || undefined}
                                data-idx={idx}
                                onMouseEnter={() => !it.disabled && setActive(idx)}
                                onMouseDown={(e) => e.preventDefault()}
                                onClick={() => choose(it)}
                                className={`flex items-center gap-2 rounded-lg px-3 py-2 text-sm ${
                                    it.disabled
                                        ? 'cursor-not-allowed opacity-50'
                                        : 'cursor-pointer'
                                } ${
                                    selected
                                        ? 'bg-accent-50 font-medium text-accent-700 dark:bg-accent-900/30 dark:text-accent-400'
                                        : isActive
                                          ? 'bg-slate-100 text-slate-900 dark:bg-slate-700 dark:text-slate-100'
                                          : 'text-slate-700 dark:text-slate-200'
                                }`}
                            >
                                <span className="min-w-0 flex-1 truncate">{it.label}</span>
                                {selected && <Check className="h-4 w-4 shrink-0" aria-hidden="true" />}
                            </div>
                        );
                    })}
                    {!options.length && <div className="px-3 py-2 text-sm text-slate-500">No options</div>}
                </div>
                </div>,
                document.body,
            )}
        </div>
    );
}
