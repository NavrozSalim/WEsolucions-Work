import { useEffect, useState } from 'react';
import { ExternalLink, Link2, X } from 'lucide-react';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';
import { purchaseLocked } from './PurchaseCheck';

/** "Add item ID": the user says which Amazon or eBay item a "Not mapped" SKU is; the app makes the link from it. */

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

/** The order's lines whose item the user can say: not mapped, or typed before (to change it). One per SKU. */
export function itemIdLines(order, storeVendors) {
    const check = order?.purchase_check;
    if (!check || purchaseLocked(check) || order.is_history || ['cancelled', 'refunded'].includes(order.status)
        || !(storeVendors || []).some((v) => ['amazon', 'ebay'].includes(v))) return [];
    const seen = new Set();
    return (check.lines || []).filter((ln) => {
        const sku = (ln.sku || '').trim().toUpperCase();
        if (!(ln.result === 'not_mapped' || ln.linked) || seen.has(sku)) return false;
        seen.add(sku);
        return true;
    });
}

/** ``small``: under the status in the orders table; else next to Recheck in the order's details. */
export function ItemIdButton({ lines, onClick, small = false }) {
    if (!lines.length || !onClick) return null;
    const missing = lines.some((ln) => ln.result === 'not_mapped');
    return (
        <button
            type="button"
            onClick={onClick}
            title={missing ? 'Type the Amazon ASIN or eBay item number of this product' : 'Change the Amazon ASIN or eBay item number of this product'}
            className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-accent-300 bg-white text-xs font-medium text-accent-700 hover:bg-accent-50 dark:border-accent-700 dark:bg-slate-900 dark:text-accent-300 dark:hover:bg-slate-800 ${small ? 'px-1.5 py-0.5' : 'min-h-8 px-2.5'}`}
        >
            <Link2 className={`shrink-0 ${small ? 'h-3 w-3' : 'h-3.5 w-3.5'}`} /> {missing ? 'Add item ID' : 'Change item ID'}
        </button>
    );
}

export function ItemIdModal({ order, lines, loading, error, onClose, onSubmit }) {
    const [values, setValues] = useState({});

    useEffect(() => {
        setValues(Object.fromEntries((lines || []).map((ln) => [ln.sku, ln.linked ? ln.vendor_url || ln.vendor_id || '' : ''])));
        // A new order opens an empty form; the list refreshing behind the dialog must not clear what is typed.
    }, [order?.id]); // eslint-disable-line react-hooks/exhaustive-deps

    if (!order) return null;

    const typed = lines.filter((ln) => (values[ln.sku] || '').trim());
    const ready = typed.length > 0 && typed.every((ln) => itemPreview(values[ln.sku]));
    const submit = (e) => {
        e.preventDefault();
        if (ready && !loading) onSubmit(typed.map((ln) => ({ sku: ln.sku, item: values[ln.sku].trim() })));
    };

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-label="Item ID">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div className="relative flex max-h-full w-full max-w-lg flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-700 dark:bg-slate-900">
                <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 dark:border-slate-700">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                        Item ID for order {order.invoice_number || order.external_order_key}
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
                        const value = values[ln.sku] || '';
                        const item = itemPreview(value);
                        return (
                            <div key={ln.sku || i} className="space-y-1.5">
                                <p className="text-sm font-medium text-slate-900 dark:text-slate-100">{ln.title || ln.sku}</p>
                                <p className="font-mono text-xs text-slate-500 dark:text-slate-400">{ln.sku || 'No SKU'}{ln.quantity > 1 ? ` × ${ln.quantity}` : ''}</p>
                                <Input
                                    aria-label={`Amazon ASIN or eBay item number for ${ln.sku}`}
                                    value={value}
                                    onChange={(e) => setValues((prev) => ({ ...prev, [ln.sku]: e.target.value }))}
                                    placeholder="Amazon ASIN or eBay item number"
                                    autoFocus={i === 0}
                                    autoComplete="off"
                                    spellCheck={false}
                                />
                                {item ? (
                                    <a href={item.url} target="_blank" rel="noreferrer" className="flex items-center gap-1 text-xs text-accent-600 hover:underline dark:text-accent-400">
                                        <ExternalLink className="h-3 w-3 shrink-0" /> <span className="break-all">{item.name}: {item.url}</span>
                                    </a>
                                ) : value.trim() ? (
                                    <p className="text-xs text-amber-700 dark:text-amber-300">
                                        Not an ASIN (like B0ABCD1234) or an eBay item number (12 digits) yet.
                                    </p>
                                ) : null}
                            </div>
                        );
                    })}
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
