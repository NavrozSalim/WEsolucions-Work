import { useEffect, useState } from 'react';
import { ArrowUp, ExternalLink, Link2, Plus, X } from 'lucide-react';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';
import { LINE_RESULT, purchaseLocked } from './PurchaseCheck';
import { usStatus } from './usStatus';

/** "Add item ID": the user says which Amazon or eBay item a "Not mapped" SKU is; the app makes the link from it.
 *  Then the button is "Add alternative": more items of the SKU, in order. The first that is in stock and makes money is
 *  bought. A catalog product can have alternatives too. */

const MAX_ITEMS = 5;   // the same as MAX_ITEMS in backend/listings/order_item_links.py

const CATALOG = 'catalog';   // stands for the SKU's catalog product in the list; the same as CATALOG there

const ASIN = /^(B[0-9A-Z]{9}|[0-9]{9}[0-9X])$/;
const EBAY_ITEM = /^[0-9]{11,15}$/;

/** What was typed (an ID or the item's link): { vendor, name, url }, or null when it is no item. The server checks it again. */
export function itemPreview(text) {
    const value = String(text || '').replace(/\s+/g, '');
    const amazon = (id) => ({ vendor: 'amazon', name: 'Amazon', url: `https://www.amazon.com/dp/${id}` });
    const ebay = (id, variation) => ({
        vendor: 'ebay', name: 'eBay', url: `https://www.ebay.com/itm/${id}${Number(variation) ? `?var=${variation}` : ''}`,
    });
    if (ASIN.test(value.toUpperCase())) return amazon(value.toUpperCase());
    if (EBAY_ITEM.test(value)) return ebay(value);
    if (!value.includes('/')) return null;
    let url;
    try {
        url = new URL(value.includes('://') ? value : `https://${value}`);
    } catch {
        return null;
    }
    const host = url.hostname.toLowerCase();
    if (host === 'amazon.com' || host.endsWith('.amazon.com')) {
        const id = (url.pathname.match(/\/(?:dp|gp\/product|gp\/aw\/d)\/([0-9A-Z]{10})(?:\/|$)/i) || [])[1]?.toUpperCase();
        return id && ASIN.test(id) ? amazon(id) : null;
    }
    if (host === 'ebay.com' || host.endsWith('.ebay.com')) {
        const id = (url.pathname.match(/\/itm\/(?:[^/]+\/)?([0-9]{11,15})(?:\/|$)/) || [])[1];
        return id ? ebay(id, url.searchParams.get('var')) : null;
    }
    return null;
}

/** The lines of an order that is not bought or completed yet: the user can say their item, or add an alternative.
 *  US vendors only. One per SKU. */
export function itemIdLines(order, storeVendors) {
    const check = order?.purchase_check;
    if (!check || purchaseLocked(check) || !['ready', 'attention'].includes(usStatus(order).key)
        || !(storeVendors || []).some((v) => ['amazon', 'ebay'].includes(v))) return [];
    const seen = new Set();
    return (check.lines || []).filter((ln) => {
        const sku = (ln.sku || '').trim().toUpperCase();
        if (seen.has(sku)) return false;
        seen.add(sku);
        return true;
    });
}

/** The items of a line, as they can be typed again: the ID, or the link when it has a chosen variation. */
function savedItems(ln) {
    if (!ln.linked) return ln.result === 'not_mapped' ? [] : [CATALOG];
    const items = ln.link_items?.length ? ln.link_items : [{ item_id: ln.vendor_id, url: ln.vendor_url }];
    return items.map((it) => (it.catalog ? CATALOG : /[?&]var=/.test(it.url || '') ? it.url : it.item_id || it.url || '')).filter(Boolean);
}

/** The catalog product of a line: { vendor_name, item_id, url }. */
const catalogItem = (ln) => (ln.link_items || []).find((it) => it.catalog)
    || { vendor_name: ln.vendor_name, item_id: ln.vendor_id, url: ln.vendor_url };

/** What the button says: Add item ID, then Add alternative. */
export function itemIdAction(lines) {
    if (lines.some((ln) => ln.result === 'not_mapped' && !ln.linked)) {
        return { label: 'Add item ID', title: 'Type the Amazon ASIN or eBay item number of this product' };
    }
    if (lines.every((ln) => savedItems(ln).length >= MAX_ITEMS)) {
        return { label: 'Change items', title: 'Change the Amazon or eBay items of this product' };
    }
    return { label: 'Add alternative', title: 'Add another Amazon or eBay item for this product, for when the first one cannot be bought. Also to change an item.' };
}

/** ``small``: under the status in the orders table; else next to Recheck in the order's details. */
export function ItemIdButton({ lines, onClick, small = false }) {
    if (!lines.length || !onClick) return null;
    const { label, title } = itemIdAction(lines);
    return (
        <button
            type="button"
            onClick={onClick}
            title={title}
            className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-accent-300 bg-white text-xs font-medium text-accent-700 hover:bg-accent-50 dark:border-accent-700 dark:bg-slate-900 dark:text-accent-300 dark:hover:bg-slate-800 ${small ? 'px-1.5 py-0.5' : 'min-h-8 px-2.5'}`}
        >
            <Link2 className={`shrink-0 ${small ? 'h-3 w-3' : 'h-3.5 w-3.5'}`} /> {label}
        </button>
    );
}

export function ItemIdModal({ order, lines, loading, error, onClose, onSubmit }) {
    const [values, setValues] = useState({});

    useEffect(() => {
        setValues(Object.fromEntries((lines || []).map((ln) => {
            const saved = savedItems(ln);
            return [ln.sku, saved.length < MAX_ITEMS ? [...saved, ''] : saved];   // an empty box for the next one
        })));
        // A new order opens an empty form; the list refreshing behind the dialog must not clear what is typed.
    }, [order?.id]); // eslint-disable-line react-hooks/exhaustive-deps

    if (!order) return null;

    const boxes = (ln) => values[ln.sku] || [''];
    const filled = (ln) => boxes(ln).map((v) => v.trim()).filter(Boolean);
    const change = (ln, fn) => setValues((prev) => ({ ...prev, [ln.sku]: fn(prev[ln.sku] || ['']) }));
    const preview = (ln, v) => itemPreview(v === CATALOG ? catalogItem(ln).url : v);
    /** The same item is in a box above this one. */
    const twice = (ln, n) => {
        const url = preview(ln, boxes(ln)[n])?.url;
        return !!url && boxes(ln).slice(0, n).some((v) => preview(ln, v)?.url === url);
    };
    /** Put an item in the empty box, or in a new one. */
    const addItem = (ln, id) => change(ln, (vs) => {
        const empty = vs.findIndex((v) => !v.trim());
        return empty < 0 ? [...vs, id] : vs.map((v, k) => (k === empty ? id : v));
    });
    const changed = lines.filter((ln) => filled(ln).length && filled(ln).join('|') !== savedItems(ln).join('|'));
    const ready = changed.length > 0 && changed.every((ln) => boxes(ln).every((v, n) => !v.trim() || ((v === CATALOG || itemPreview(v)) && !twice(ln, n))));
    const submit = (e) => {
        e.preventDefault();
        if (!ready || loading) return;
        onSubmit(changed.map((ln) => {
            const [item, ...alternatives] = filled(ln);
            return { sku: ln.sku, item, alternatives };
        }));
    };
    const withSaved = lines.some((ln) => savedItems(ln).length);
    const focusOn = lines.findIndex((ln) => !boxes(ln).at(-1)?.trim());

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-label={withSaved ? 'Items' : 'Item ID'}>
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div className="relative flex max-h-full w-full max-w-lg flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-700 dark:bg-slate-900">
                <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 dark:border-slate-700">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                        {withSaved ? 'Items' : 'Item ID'} for order {order.invoice_number || order.external_order_key}
                    </h2>
                    <button type="button" aria-label="Close" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={onClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>
                <form onSubmit={submit} className="space-y-4 overflow-y-auto px-6 py-4">
                    {error && (
                        <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-800 dark:bg-rose-900/20 dark:text-rose-300">
                            {error}
                        </div>
                    )}
                    {lines.map((ln, i) => {
                        const list = boxes(ln);
                        return (
                            <div key={ln.sku || i} className="space-y-2">
                                <p className="text-sm font-medium text-slate-900 dark:text-slate-100">{ln.title || ln.sku}</p>
                                <p className="font-mono text-xs text-slate-500 dark:text-slate-400">{ln.sku || 'No SKU'}{ln.quantity > 1 ? ` × ${ln.quantity}` : ''}
                                    {lines.length > 1 && LINE_RESULT[ln.result] && <span className={`font-sans ${LINE_RESULT[ln.result].cls}`}> · {LINE_RESULT[ln.result].label}</span>}
                                </p>
                                {list.map((value, n) => {
                                    const fromCatalog = value === CATALOG;
                                    const item = preview(ln, value);
                                    const product = fromCatalog ? catalogItem(ln) : null;
                                    const name = n ? `Alternative ${n}` : 'Item';
                                    return (
                                        <div key={n} className="space-y-1">
                                            {list.length > 1 && (
                                                <div className="flex items-center justify-between gap-2 text-xs">
                                                    <span className="font-medium text-slate-600 dark:text-slate-300">{name}{n === 0 ? ' (bought first)' : ''}</span>
                                                    {value.trim() && (
                                                        <span className="flex items-center gap-1">
                                                            {n > 0 && (
                                                                <button
                                                                    type="button"
                                                                    onClick={() => change(ln, (vs) => [vs[n], ...vs.filter((_, k) => k !== n)])}
                                                                    title="Put this item first: the app then buys it before the others"
                                                                    className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-medium text-accent-700 hover:bg-slate-100 dark:text-accent-300 dark:hover:bg-slate-800"
                                                                >
                                                                    <ArrowUp className="h-3 w-3" /> Buy first
                                                                </button>
                                                            )}
                                                            {!fromCatalog && (n > 0 || list.includes(CATALOG)) && (
                                                                <button
                                                                    type="button"
                                                                    aria-label={`Remove ${name}`}
                                                                    title="Remove this item"
                                                                    onClick={() => change(ln, (vs) => vs.filter((_, k) => k !== n))}
                                                                    className="rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                                                                >
                                                                    <X className="h-3.5 w-3.5" />
                                                                </button>
                                                            )}
                                                        </span>
                                                    )}
                                                </div>
                                            )}
                                            {fromCatalog ? (
                                                <p className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-700 dark:border-slate-700 dark:bg-slate-800/60 dark:text-slate-200">
                                                    From your catalog: {[product.vendor_name, product.item_id].filter(Boolean).join(' ')}
                                                </p>
                                            ) : <Input
                                                aria-label={`${n ? `${name}: ` : ''}Amazon ASIN or eBay item number for ${ln.sku}`}
                                                value={value}
                                                onChange={(e) => change(ln, (vs) => vs.map((v, k) => (k === n ? e.target.value : v)))}
                                                placeholder="Amazon ASIN or eBay item number"
                                                autoFocus={i === Math.max(0, focusOn) && n === list.length - 1}
                                                autoComplete="off"
                                                spellCheck={false}
                                            />}
                                            {item && twice(ln, n) ? (
                                                <p className="text-xs text-amber-700 dark:text-amber-300">This item is already in the list.</p>
                                            ) : item ? (
                                                <a href={item.url} target="_blank" rel="noreferrer" className="flex items-center gap-1 text-xs text-accent-600 hover:underline dark:text-accent-400">
                                                    <ExternalLink className="h-3 w-3 shrink-0" /> <span className="break-all">{item.name}: {item.url}</span>
                                                </a>
                                            ) : value.trim() && !fromCatalog ? (
                                                <p className="text-xs text-amber-700 dark:text-amber-300">
                                                    Not an ASIN (like B0ABCD1234) or an eBay item number (12 digits) yet.
                                                </p>
                                            ) : null}
                                        </div>
                                    );
                                })}
                                {ln.opens && list.filter((v) => v.trim()).length < MAX_ITEMS && !list.some((v) => v.trim().toUpperCase() === ln.opens) && (
                                    <p className="text-xs text-slate-600 dark:text-slate-300">
                                        The link opens {ln.opens} now.{' '}
                                        <button type="button" onClick={() => addItem(ln, ln.opens)} className="font-medium text-accent-700 hover:underline dark:text-accent-300">
                                            Use {ln.opens} as the alternative
                                        </button>
                                    </p>
                                )}
                                {list.length < MAX_ITEMS && list.every((v) => v.trim()) && (
                                    <button
                                        type="button"
                                        onClick={() => change(ln, (vs) => [...vs, ''])}
                                        className="inline-flex items-center gap-1 text-xs font-medium text-accent-700 hover:underline dark:text-accent-300"
                                    >
                                        <Plus className="h-3 w-3" /> Add alternative
                                    </button>
                                )}
                            </div>
                        );
                    })}
                    {withSaved && (
                        <p className="text-xs text-slate-600 dark:text-slate-300">
                            The app buys the first item. If it is out of stock, makes a loss, became another product or its page
                            cannot be read, the app takes the alternative.
                            {order.purchase_check?.purchase_status === 'failed' && ' The last purchase of this order failed: to buy the alternative now, click Buy first next to it.'}
                        </p>
                    )}
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                        Open the link to see if it is the right product. The app keeps the item for this SKU in this store, so
                        later orders find it too. Price and stock on the marketplace do not change.
                    </p>
                    <div className="flex justify-end gap-2 pt-1">
                        <Button variant="secondary" type="button" onClick={onClose} disabled={loading}>Cancel</Button>
                        <Button variant="primary" type="submit" disabled={loading || !ready}>
                            {loading ? 'Saving…' : 'Save and check'}
                        </Button>
                    </div>
                </form>
            </div>
        </div>
    );
}
