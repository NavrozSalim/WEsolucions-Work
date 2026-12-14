import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, CheckCircle2, Loader2, Redo2, RotateCcw, Undo2 } from 'lucide-react';

// Orders Sheet: the orders on this page as a spreadsheet. Type, paste (from Excel or Google
// Sheets), clear, undo; every change saves at once. Customer, address and notes edits are kept
// over the marketplace data (Fetch does not undo them); grey cells come from the marketplace only.

const WIDTHS_KEY = 'ordersSheetWidths';

function money(cents, currency = 'AUD') {
    if (cents == null || Number.isNaN(Number(cents))) return '';
    return `${currency === 'AUD' ? 'A$' : `${currency} `}${(Number(cents) / 100).toFixed(2)}`;
}

function day(value) {
    if (!value) return '';
    const m = typeof value === 'string' && /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
    if (m && value.length === 10) return `${m[3]}/${m[2]}/${m[1]}`;
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    return d.toLocaleDateString('en-AU', { day: '2-digit', month: '2-digit', year: 'numeric' });
}

const isPurchased = (o) => o.purchase_check?.purchase_status === 'purchased';
const currentTracking = (o) => (o.tracking?.current || [])[0] || null;
const d = (o) => o.details || {};
const ship = (o) => d(o).shippingAddress || {};

function customerName(o) {
    const c = d(o).customer || {};
    if (o.edits?.name) return o.edits.name.value;
    return c.name || [c.firstName, c.lastName].filter(Boolean).join(' ') || '';
}

/** Sheet columns. ``edit`` says when a cell can be typed in; read-only cells are grey. */
export const SHEET_COLUMNS = [
    { key: 'invoice', label: 'Order', w: 130, get: (o) => o.invoice_number || o.external_order_key || '' },
    { key: 'date', label: 'Date', w: 92, get: (o) => day(d(o).dates?.orderedAt || o.created_at) },
    { key: 'status', label: 'Status', w: 120 },
    { key: 'name', label: 'Name', w: 160, get: customerName, edit: () => true },
    { key: 'phone', label: 'Phone', w: 120, get: (o) => d(o).customer?.phone || '', edit: () => true },
    { key: 'email', label: 'Email', w: 190, get: (o) => d(o).customer?.email || '', edit: () => true },
    { key: 'company', label: 'Company', w: 130, get: (o) => ship(o).company || d(o).customer?.company || '', edit: () => true },
    { key: 'line1', label: 'Address 1', w: 190, get: (o) => ship(o).line1 || '', edit: () => true },
    { key: 'line2', label: 'Address 2', w: 130, get: (o) => ship(o).line2 || '', edit: () => true },
    { key: 'city', label: 'Suburb', w: 120, get: (o) => ship(o).city || '', edit: () => true },
    { key: 'state', label: 'State', w: 64, get: (o) => ship(o).state || '', edit: () => true },
    { key: 'postcode', label: 'Postcode', w: 80, get: (o) => ship(o).postcode || '', edit: () => true },
    { key: 'country', label: 'Country', w: 72, get: (o) => ship(o).country || '', edit: () => true },
    {
        key: 'items', label: 'Items', w: 200,
        get: (o) => (d(o).lineItems || []).map((it) => `${it?.sku || it?.title || '?'} ×${it?.quantity ?? 1}`).join(', '),
    },
    { key: 'total', label: 'Total', w: 90, align: 'right', get: (o) => money(d(o).totals?.totalCents ?? o.total_amount_cents, d(o).totals?.currency || 'AUD') },
    {
        key: 'vendor_po', label: 'Vendor PO', w: 150, get: (o) => o.purchase_check?.vendor_order_number || '',
        edit: isPurchased, why: 'Only a purchased order has a vendor order number.',
    },
    {
        key: 'tracking', label: 'Tracking', w: 150, get: (o) => currentTracking(o)?.tracking_number || '',
        edit: (o) => isPurchased(o) || !!currentTracking(o), why: 'Tracking is added once the order is purchased.',
    },
    {
        key: 'carrier', label: 'Carrier', w: 110, get: (o) => currentTracking(o)?.carrier || '',
        edit: (o) => !!currentTracking(o), why: 'Add a tracking number first.',
    },
    { key: 'notes', label: 'Notes', w: 220, get: (o) => d(o).notes || '', edit: () => true },
];
// Cells that cannot be emptied (the server keeps a number once it has one).
const NOT_CLEARABLE = new Set(['vendor_po', 'tracking']);

function parseTsv(text) {
    const rows = [];
    let row = [];
    let cur = '';
    let quoted = false;
    for (let i = 0; i < text.length; i += 1) {
        const ch = text[i];
        if (quoted) {
            if (ch === '"' && text[i + 1] === '"') { cur += '"'; i += 1; } else if (ch === '"') quoted = false;
            else cur += ch;
        } else if (ch === '"' && cur === '') quoted = true;
        else if (ch === '\t') { row.push(cur); cur = ''; } else if (ch === '\n' || ch === '\r') {
            if (ch === '\r' && text[i + 1] === '\n') i += 1;
            row.push(cur); rows.push(row); row = []; cur = '';
        } else cur += ch;
    }
    if (cur !== '' || row.length) { row.push(cur); rows.push(row); }
    return rows;
}

const tsvCell = (v) => (/[\t\n"]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);

function loadWidths() {
    try { return JSON.parse(localStorage.getItem(WIDTHS_KEY) || '{}') || {}; } catch { return {}; }
}

const defaultStatus = (o) => o.purchase_check?.purchase_status || o.purchase_check?.status || o.status || '';

export default function OrdersSheet({ orders, onSave, statusText = defaultStatus, rowOffset = 0 }) {
    const cols = useMemo(() => SHEET_COLUMNS.map((c) => (c.key === 'status' ? { ...c, get: statusText } : c)), [statusText]);
    const [active, setActive] = useState({ r: 0, c: 3 });
    const [anchor, setAnchor] = useState(null); // other corner of the selected range
    const [editing, setEditing] = useState(null); // { value }
    const [drafts, setDrafts] = useState({}); // "id:field" -> value shown while it saves
    const [errors, setErrors] = useState({}); // "id:field" -> why it did not save
    const [busy, setBusy] = useState(0);
    const [lastSaved, setLastSaved] = useState(null);
    const [undo, setUndo] = useState([]);
    const [redo, setRedo] = useState([]);
    const [widths, setWidths] = useState(loadWidths);
    const gridRef = useRef(null);
    const dragging = useRef(false);
    const editRef = useRef(null); // the open edit; cleared on save so Enter + blur save once
    editRef.current = editing;
    const posRef = useRef({ active, anchor }); // latest position, for key repeats faster than renders
    posRef.current = { active, anchor };

    const rows = orders.length;
    const r0 = Math.min(active.r, rows - 1);
    const range = useMemo(() => {
        const a = anchor || active;
        return { r1: Math.min(a.r, active.r), r2: Math.max(a.r, active.r), c1: Math.min(a.c, active.c), c2: Math.max(a.c, active.c) };
    }, [anchor, active]);

    useEffect(() => {
        if (rows && active.r >= rows) { setActive({ r: rows - 1, c: active.c }); setAnchor(null); }
    }, [rows, active]);

    const value = useCallback((o, col) => {
        const k = `${o.id}:${col.key}`;
        if (k in drafts) return drafts[k];
        return String(col.get(o) ?? '');
    }, [drafts]);
    const editable = (o, col) => !!col.edit && col.edit(o);

    // Keyboard moves keep the active cell in view inside the sheet (never scrolls the page),
    // clear of the frozen header row and Order column.
    const scrollNext = useRef(false);
    useEffect(() => {
        if (!scrollNext.current) return;
        scrollNext.current = false;
        const g = gridRef.current;
        const el = g?.querySelector(`[data-cell="${r0}:${active.c}"]`);
        if (!g || !el) return;
        const gr = g.getBoundingClientRect();
        const cr = el.getBoundingClientRect();
        const top = gr.top + 32;
        const bottom = gr.top + g.clientHeight;
        if (cr.top < top) g.scrollTop -= top - cr.top;
        else if (cr.bottom > bottom) g.scrollTop += cr.bottom - bottom;
        if (active.c > 0) {
            const left = gr.left + 44 + (widths.invoice || SHEET_COLUMNS[0].w);
            const right = gr.left + g.clientWidth;
            if (cr.left < left) g.scrollLeft -= left - cr.left;
            else if (cr.right > right) g.scrollLeft += cr.right - right;
        }
    }, [r0, active.c, widths]);

    /** Save cell changes [{o, col, before, after}]; ``record`` false when undoing/redoing. */
    const save = useCallback((changes, { record = true, fromUndo = null } = {}) => {
        const real = changes.filter((ch) => ch.after !== ch.before);
        if (!real.length) return;
        const keys = real.map((ch) => `${ch.o.id}:${ch.col.key}`);
        setDrafts((prev) => ({ ...prev, ...Object.fromEntries(real.map((ch, i) => [keys[i], ch.after ?? ''])) }));
        setErrors((prev) => { const n = { ...prev }; keys.forEach((k) => delete n[k]); return n; });
        setBusy((b) => b + 1);
        onSave(real.map((ch) => ({ order_id: ch.o.id, field: ch.col.key, value: ch.after })))
            .then((res) => {
                const failed = {};
                (res?.errors || []).forEach((e) => { failed[`${e.order_id}:${e.field}`] = e.detail || 'Not saved.'; });
                if (Object.keys(failed).length) setErrors((prev) => ({ ...prev, ...failed }));
                else setLastSaved(new Date());
                // Undo / redo only what saved.
                const done = real.filter((ch, i) => !failed[keys[i]]);
                if (!done.length) return;
                if (record) { setUndo((u) => [...u.slice(-99), done]); setRedo([]); }
                if (fromUndo === 'undo') setRedo((r) => [...r, done]);
                if (fromUndo === 'redo') setUndo((u) => [...u, done]);
            })
            .catch((err) => {
                const why = err?.response?.data?.detail || 'Could not save. Check your connection and try again.';
                setErrors((prev) => ({ ...prev, ...Object.fromEntries(keys.map((k) => [k, why])) }));
            })
            .finally(() => {
                setDrafts((prev) => { const n = { ...prev }; keys.forEach((k) => delete n[k]); return n; });
                setBusy((b) => b - 1);
            });
    }, [onSave]);

    const move = (dr, dc, extend = false) => {
        const cur = posRef.current.active;
        const r = Math.max(0, Math.min(rows - 1, Math.min(cur.r, rows - 1) + dr));
        const c = Math.max(0, Math.min(cols.length - 1, cur.c + dc));
        const nextAnchor = extend ? (posRef.current.anchor || cur) : null;
        posRef.current = { active: { r, c }, anchor: nextAnchor };
        setAnchor(nextAnchor);
        scrollNext.current = true;
        setActive({ r, c });
    };

    const focusGrid = () => requestAnimationFrame(() => gridRef.current?.focus({ preventScroll: true }));

    const startEdit = (initial) => {
        const o = orders[r0];
        const col = cols[active.c];
        if (!o || !editable(o, col)) return;
        setAnchor(null);
        const next = { value: initial ?? value(o, col) };
        editRef.current = next;
        setEditing(next);
    };

    const commit = (dr = 0, dc = 0) => {
        const open = editRef.current;
        if (!open) return;
        editRef.current = null;
        const o = orders[r0];
        const col = cols[active.c];
        const before = value(o, col);
        const after = col.key === 'notes' ? open.value : open.value.trim();
        setEditing(null);
        if (after !== before) {
            if (!after && NOT_CLEARABLE.has(col.key)) {
                setErrors((prev) => ({ ...prev, [`${o.id}:${col.key}`]: `${col.label} cannot be cleared.` }));
            } else save([{ o, col, before, after }]);
        }
        if (dr || dc) move(dr, dc);
        focusGrid();
    };

    const cellsInRange = () => {
        const out = [];
        for (let r = range.r1; r <= range.r2; r += 1) {
            for (let c = range.c1; c <= range.c2; c += 1) out.push({ o: orders[r], col: cols[c] });
        }
        return out;
    };

    const clearRange = () => {
        const changes = cellsInRange()
            .filter(({ o, col }) => o && editable(o, col) && !NOT_CLEARABLE.has(col.key))
            .map(({ o, col }) => ({ o, col, before: value(o, col), after: '' }));
        save(changes);
    };

    const revertRange = () => {
        const changes = cellsInRange()
            .filter(({ o, col }) => o?.edits?.[col.key])
            .map(({ o, col }) => ({ o, col, before: value(o, col), after: null }));
        save(changes);
    };

    const runUndo = (redoing = false) => {
        const stack = redoing ? redo : undo;
        if (!stack.length) return;
        const batch = stack[stack.length - 1];
        (redoing ? setRedo : setUndo)(stack.slice(0, -1));
        // Both stacks hold batches as they were applied; undoing or redoing one puts each cell back.
        const back = batch.map((ch) => {
            const o = orders.find((x) => x.id === ch.o.id) || ch.o;
            return { o, col: ch.col, before: value(o, ch.col), after: ch.before };
        });
        save(back, { record: false, fromUndo: redoing ? 'redo' : 'undo' });
    };

    const onKeyDown = (e) => {
        if (editing) return; // the cell input handles its own keys
        const mod = e.ctrlKey || e.metaKey;
        const k = e.key;
        if (mod && (k === 'z' || k === 'Z')) { e.preventDefault(); runUndo(e.shiftKey); return; }
        if (mod && (k === 'y' || k === 'Y')) { e.preventDefault(); runUndo(true); return; }
        if (mod && (k === 'a' || k === 'A')) { e.preventDefault(); setAnchor({ r: 0, c: 0 }); setActive({ r: rows - 1, c: cols.length - 1 }); return; }
        const arrows = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
        if (arrows[k]) {
            e.preventDefault();
            const [dr, dc] = arrows[k];
            if (mod) move(dr * rows, dc * cols.length, e.shiftKey);
            else move(dr, dc, e.shiftKey);
            return;
        }
        if (k === 'Tab') { e.preventDefault(); move(0, e.shiftKey ? -1 : 1); return; }
        if (k === 'Enter' || k === 'F2') { e.preventDefault(); startEdit(); return; }
        if (k === 'Delete' || k === 'Backspace') { e.preventDefault(); clearRange(); return; }
        if (k === 'Escape') { setAnchor(null); return; }
        if (k === 'PageDown' || k === 'PageUp') { e.preventDefault(); move(k === 'PageDown' ? 15 : -15, 0, e.shiftKey); return; }
        if (k === 'Home' || k === 'End') { e.preventDefault(); move(0, k === 'Home' ? -cols.length : cols.length, e.shiftKey); return; }
        if (k.length === 1 && !mod && !e.altKey) {
            const o = orders[r0];
            if (o && editable(o, cols[active.c])) { e.preventDefault(); startEdit(k); }
        }
    };

    const onCopy = (e) => {
        if (editing) return;
        const lines = [];
        for (let r = range.r1; r <= range.r2; r += 1) {
            const cells = [];
            for (let c = range.c1; c <= range.c2; c += 1) cells.push(tsvCell(orders[r] ? value(orders[r], cols[c]) : ''));
            lines.push(cells.join('\t'));
        }
        e.clipboardData.setData('text/plain', lines.join('\n'));
        e.preventDefault();
    };

    const onPaste = (e) => {
        if (editing) return;
        const text = e.clipboardData.getData('text/plain');
        if (!text) return;
        e.preventDefault();
        const block = parseTsv(text);
        const changes = [];
        const single = block.length === 1 && block[0].length === 1;
        const multi = range.r2 > range.r1 || range.c2 > range.c1;
        const put = (r, c, v) => {
            const o = orders[r];
            const col = cols[c];
            if (!o || !col || !editable(o, col)) return;
            const after = col.key === 'notes' ? v : v.trim();
            if (!after && NOT_CLEARABLE.has(col.key)) return;
            changes.push({ o, col, before: value(o, col), after });
        };
        if (single && multi) {
            // One copied value fills the whole selection, like Sheets.
            for (let r = range.r1; r <= range.r2; r += 1) for (let c = range.c1; c <= range.c2; c += 1) put(r, c, block[0][0]);
        } else {
            block.forEach((line, i) => line.forEach((v, j) => put(range.r1 + i, range.c1 + j, v)));
            const lastR = Math.min(rows - 1, range.r1 + block.length - 1);
            const lastC = Math.min(cols.length - 1, range.c1 + Math.max(...block.map((l) => l.length)) - 1);
            setAnchor({ r: range.r1, c: range.c1 });
            setActive({ r: lastR, c: lastC });
        }
        save(changes);
    };

    const onCellMouseDown = (e, r, c) => {
        if (e.button !== 0) return;
        if (editRef.current) commit();
        const cur = posRef.current;
        const nextAnchor = e.shiftKey ? (cur.anchor || cur.active) : { r, c };
        posRef.current = { active: { r, c }, anchor: nextAnchor };
        setAnchor(nextAnchor);
        setActive({ r, c });
        dragging.current = true;
        gridRef.current?.focus({ preventScroll: true });
        e.preventDefault();
    };
    const onCellMouseEnter = (r, c) => {
        if (!dragging.current) return;
        posRef.current = { ...posRef.current, active: { r, c } };
        setActive({ r, c });
    };
    useEffect(() => {
        const up = () => { dragging.current = false; };
        window.addEventListener('mouseup', up);
        return () => window.removeEventListener('mouseup', up);
    }, []);

    const startResize = (e, key) => {
        e.preventDefault();
        e.stopPropagation();
        const startX = e.clientX;
        const start = widths[key] || cols.find((c) => c.key === key).w;
        const onMove = (ev) => setWidths((w) => ({ ...w, [key]: Math.max(48, start + ev.clientX - startX) }));
        const onUp = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onUp);
            setWidths((w) => { try { localStorage.setItem(WIDTHS_KEY, JSON.stringify(w)); } catch { /* full */ } return w; });
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
    };

    const activeOrder = orders[r0];
    const activeCol = cols[active.c];
    const activeKey = activeOrder ? `${activeOrder.id}:${activeCol.key}` : '';
    const activeEdit = activeOrder?.edits?.[activeCol.key];
    const errorCount = Object.keys(errors).length;
    const rangeHasEdits = cellsInRange().some(({ o, col }) => o?.edits?.[col.key]);
    const nameBox = `${activeCol.label} · ${activeOrder ? (activeOrder.invoice_number || rowOffset + r0 + 1) : ''}`;
    const barValue = editing ? editing.value : activeOrder ? value(activeOrder, activeCol) : '';

    return (
        <div className="min-w-0">
            {/* Formula bar: which cell, its full value, and the save state. */}
            <div className="flex flex-wrap items-center gap-2 border-b border-slate-100 px-3 py-2 text-xs dark:border-slate-800">
                <span className="w-44 shrink-0 truncate rounded-md bg-slate-100 px-2 py-1 font-medium text-slate-600 dark:bg-slate-800 dark:text-slate-300" title={nameBox}>{nameBox}</span>
                <span className="min-w-0 flex-1 truncate px-1 text-slate-700 dark:text-slate-200" title={barValue}>
                    {barValue || <span className="text-slate-400">{activeOrder && !editable(activeOrder, activeCol) ? (activeCol.why || 'From the marketplace (read-only)') : ''}</span>}
                </span>
                {activeEdit && (
                    <span className="shrink-0 text-amber-600 dark:text-amber-400" title="What the marketplace sent">
                        Marketplace: {activeEdit.was || '(blank)'}
                    </span>
                )}
                <div className="flex shrink-0 items-center gap-1">
                    <button type="button" onClick={() => { runUndo(false); focusGrid(); }} disabled={!undo.length} title="Undo (Ctrl+Z)" aria-label="Undo"
                        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-slate-600 hover:bg-slate-100 disabled:opacity-30 dark:text-slate-300 dark:hover:bg-slate-800">
                        <Undo2 className="h-4 w-4" />
                    </button>
                    <button type="button" onClick={() => { runUndo(true); focusGrid(); }} disabled={!redo.length} title="Redo (Ctrl+Y)" aria-label="Redo"
                        className="inline-flex h-7 w-7 items-center justify-center rounded-md text-slate-600 hover:bg-slate-100 disabled:opacity-30 dark:text-slate-300 dark:hover:bg-slate-800">
                        <Redo2 className="h-4 w-4" />
                    </button>
                    <button type="button" onClick={() => { revertRange(); focusGrid(); }} disabled={!rangeHasEdits}
                        title="Put the selected cells back to what the marketplace sent"
                        className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-slate-600 hover:bg-slate-100 disabled:opacity-30 dark:text-slate-300 dark:hover:bg-slate-800">
                        <RotateCcw className="h-3.5 w-3.5" /> Revert
                    </button>
                </div>
                <span className="shrink-0 text-slate-500 dark:text-slate-400" aria-live="polite">
                    {busy > 0 ? (
                        <span className="inline-flex items-center gap-1"><Loader2 className="h-3.5 w-3.5 animate-spin" /> Saving…</span>
                    ) : errorCount ? (
                        <span className="inline-flex items-center gap-1 text-rose-600 dark:text-rose-400" title={Object.values(errors).join('\n')}>
                            <AlertCircle className="h-3.5 w-3.5" /> {errorCount} cell{errorCount === 1 ? '' : 's'} not saved
                        </span>
                    ) : lastSaved ? (
                        <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400"><CheckCircle2 className="h-3.5 w-3.5" /> All changes saved</span>
                    ) : 'Type or paste to edit'}
                </span>
            </div>

            <div
                ref={gridRef}
                role="grid"
                aria-label="Orders sheet"
                aria-rowcount={rows + 1}
                tabIndex={0}
                onKeyDown={onKeyDown}
                onCopy={onCopy}
                onPaste={onPaste}
                className="relative max-h-[calc(100dvh-16rem)] min-h-64 overflow-auto outline-none select-none"
            >
                <table className="table-fixed border-separate border-spacing-0 text-xs" style={{ width: 44 + cols.reduce((sum, c) => sum + (widths[c.key] || c.w), 0) }}>
                    <colgroup>
                        <col style={{ width: 44 }} />
                        {cols.map((c) => <col key={c.key} style={{ width: widths[c.key] || c.w }} />)}
                    </colgroup>
                    <thead>
                        <tr>
                            <th className="sticky top-0 left-0 z-30 h-8 border-r border-b border-slate-200 bg-slate-100 dark:border-slate-700 dark:bg-slate-800" />
                            {cols.map((c, ci) => (
                                <th
                                    key={c.key}
                                    scope="col"
                                    className={`sticky top-0 z-20 h-8 border-r border-b border-slate-200 px-2 text-left font-semibold whitespace-nowrap dark:border-slate-700 ${
                                        ci >= range.c1 && ci <= range.c2 ? 'bg-accent-100 text-accent-800 dark:bg-accent-900/50 dark:text-accent-200' : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                                    } ${ci === 0 ? 'z-30' : ''}`}
                                    style={ci === 0 ? { left: 44 } : undefined}
                                >
                                    <span className="flex items-center gap-1 truncate">
                                        {c.label}
                                        {!c.edit && <span className="text-[10px] font-normal text-slate-400" title="From the marketplace (read-only)">🔒</span>}
                                    </span>
                                    <span
                                        role="separator"
                                        aria-orientation="vertical"
                                        title="Drag to resize"
                                        onMouseDown={(e) => startResize(e, c.key)}
                                        className="absolute top-0 right-0 h-full w-1.5 cursor-col-resize hover:bg-accent-400/60"
                                    />
                                </th>
                            ))}
                        </tr>
                    </thead>
                    <tbody>
                        {orders.map((o, r) => {
                            const rowOn = r >= range.r1 && r <= range.r2;
                            return (
                                <tr key={o.id}>
                                    <th
                                        scope="row"
                                        className={`sticky left-0 z-10 h-8 border-r border-b border-slate-200 px-1 text-center font-normal tabular-nums dark:border-slate-700 ${
                                            rowOn ? 'bg-accent-100 text-accent-800 dark:bg-accent-900/50 dark:text-accent-200' : 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400'
                                        }`}
                                    >
                                        {rowOffset + r + 1}
                                    </th>
                                    {cols.map((col, c) => {
                                        const key = `${o.id}:${col.key}`;
                                        const isActive = r === r0 && c === active.c;
                                        const inRange = rowOn && c >= range.c1 && c <= range.c2;
                                        const canEdit = editable(o, col);
                                        const edited = o.edits?.[col.key];
                                        const err = errors[key];
                                        const saving = key in drafts;
                                        const v = value(o, col);
                                        const tip = err || (edited ? `Changed by you · marketplace: ${edited.was || '(blank)'}` : v);
                                        return (
                                            <td
                                                key={col.key}
                                                data-cell={`${r}:${c}`}
                                                role="gridcell"
                                                aria-selected={inRange}
                                                aria-readonly={!canEdit}
                                                title={tip}
                                                onMouseDown={(e) => onCellMouseDown(e, r, c)}
                                                onMouseEnter={() => onCellMouseEnter(r, c)}
                                                onDoubleClick={() => startEdit()}
                                                className={`relative h-8 border-r border-b border-slate-100 px-2 dark:border-slate-800 ${
                                                    c === 0 ? 'sticky z-10 font-medium' : ''
                                                } ${
                                                    err ? 'bg-rose-50 dark:bg-rose-950'
                                                        : inRange && !isActive ? 'bg-accent-50 dark:bg-slate-800'
                                                            : canEdit ? 'bg-white dark:bg-slate-900' : 'bg-slate-50 text-slate-500 dark:bg-slate-950 dark:text-slate-400'
                                                } ${col.align === 'right' ? 'text-right tabular-nums' : ''} ${saving ? 'text-slate-400' : ''}`}
                                                style={c === 0 ? { left: 44 } : undefined}
                                            >
                                                {isActive && editing ? (
                                                    <input
                                                        autoFocus
                                                        aria-label={`${col.label} of ${o.invoice_number || 'order'}`}
                                                        value={editing.value}
                                                        onChange={(e) => { const next = { value: e.target.value }; editRef.current = next; setEditing(next); }}
                                                        onFocus={(e) => { const n = e.target.value.length; e.target.setSelectionRange(n, n); }}
                                                        onBlur={() => commit()}
                                                        onKeyDown={(e) => {
                                                            e.stopPropagation();
                                                            if (e.key === 'Enter') { e.preventDefault(); commit(e.shiftKey ? -1 : 1, 0); }
                                                            else if (e.key === 'Tab') { e.preventDefault(); commit(0, e.shiftKey ? -1 : 1); }
                                                            else if (e.key === 'Escape') { e.preventDefault(); editRef.current = null; setEditing(null); focusGrid(); }
                                                        }}
                                                        className="absolute inset-0 z-20 h-full w-full min-w-full border-2 border-accent-500 bg-white px-1.5 text-xs text-slate-900 outline-none select-text dark:bg-slate-800 dark:text-slate-100"
                                                    />
                                                ) : (
                                                    <span className="block truncate">{v}</span>
                                                )}
                                                {edited && !err && (
                                                    <span aria-hidden="true" className="pointer-events-none absolute top-0 right-0 h-0 w-0 border-t-[7px] border-l-[7px] border-t-amber-500 border-l-transparent" />
                                                )}
                                                {err && (
                                                    <span aria-hidden="true" className="pointer-events-none absolute top-0 right-0 h-0 w-0 border-t-[7px] border-l-[7px] border-t-rose-500 border-l-transparent" />
                                                )}
                                                {isActive && !editing && (
                                                    <span aria-hidden="true" className="pointer-events-none absolute -inset-px z-10 border-2 border-accent-500" />
                                                )}
                                            </td>
                                        );
                                    })}
                                </tr>
                            );
                        })}
                    </tbody>
                </table>
            </div>
            <p className="border-t border-slate-100 px-3 py-1.5 text-[11px] text-slate-500 dark:border-slate-800 dark:text-slate-400">
                Double-click or start typing to edit · Enter or Tab saves · Ctrl+C / Ctrl+V copy and paste with Excel or Google Sheets · Delete clears · Ctrl+Z undo ·
                <span className="mx-1 inline-block h-0 w-0 border-t-[6px] border-l-[6px] border-t-amber-500 border-l-transparent align-top" />changed by you (kept when orders are fetched again) · grey cells come from the marketplace
                {activeKey && errors[activeKey] && <span className="ml-2 text-rose-600 dark:text-rose-400">· {errors[activeKey]}</span>}
            </p>
        </div>
    );
}
