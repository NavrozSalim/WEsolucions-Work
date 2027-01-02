import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
    BadgePercent,
    Ban,
    CheckCircle2,
    ChevronDown,
    ChevronLeft,
    ChevronRight,
    ChevronUp,
    ExternalLink,
    FileDown,
    FlaskConical,
    List as ListIcon,
    MoreHorizontal,
    Mail,
    MapPin,
    MessageSquare,
    Phone,
    RefreshCw,
    Store as StoreIcon,
    Truck,
    Sheet as SheetIcon,
    ShoppingCart,
    Upload,
    UploadCloud,
    X,
    Laptop,
} from 'lucide-react';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';
import Select from '../../components/ui/Select';
import PageHeader from '../../components/design/PageHeader';
import EmptyState from '../../components/design/EmptyState';
import { getCatalogStores } from '../../services/catalogService';
import { autoBuyVendorLabel, autoBuyVendorsLabel } from '../../components/stores/AutoPurchasingStep';
import {
    cancelOrder,
    completeOrderShipping,
    partialRefundOrder,
    createTestOrder,
    downloadOrdersTemplate,
    exportOrdersExcel,
    getBunningsCarriers,
    getReverbShippingProviders,
    getOrderCancelReasons,
    getOrders,
    getOrdersFetch,
    processAllOrders,
    processOrderPurchase,
    stopOrderPurchase,
    setVendorOrderNumber,
    recheckOrderId,
    recheckOrderPurchase,
    getOrderTracking,
    uploadOrderTracking,
    getStoreTracking,
    importOrdersFile,
    markOrderPurchased,
    markTrackingUploaded,
    saveOrderItemLinks,
    saveOrderTracking,
    saveOrdersSheet,
    startOrdersFetch,
    submitOrderShipping,
} from '../../services/listingService';
import ConfirmModal from '../../components/ui/ConfirmModal';
import { AttentionNote, forceText, PurchaseCheckBadge, PurchaseCheckPanel, PurchaseStatusSummary, purchaseLocked, UsStatusSummary } from './PurchaseCheck';
import { US_FILTERS, usStatus } from './usStatus';
import { BotStatusLine, ReplaceTrackingModal, TrackingCell, TrackingDetails, UploadTrackingModal, trackingArrival } from './OrderTracking';
import { feedFilesToInput, fileMatchesAccept, useFileDrag } from '../../components/ui/FileDropzone';
import DropdownMenu from '../../components/ui/DropdownMenu';
import OrdersSheet, { placedAt, sheetCellValue, shipByText } from './OrdersSheet';
import { ItemIdButton, itemIdLines, ItemIdModal } from './ItemIdModal';
import ExportModal from './ExportModal';
import FetchLaptops from './FetchLaptops';
import BuyingLaptop from './BuyingLaptop';

// Last orders list of each store, kept while the app is open: coming back to Orders shows it
// at once and refreshes it quietly, instead of an empty page behind "Loading orders…".
const ordersCache = new Map();
const PAGE_SIZES = [25, 50, 100, 200];
const PAGE_SIZE_KEY = 'ordersPageSize';

function pageNumbers(current, total) {
    // 1 … 4 5 6 … 20: first, last, and two either side of the current page.
    const out = [];
    for (let n = 1; n <= total; n += 1) {
        if (n === 1 || n === total || Math.abs(n - current) <= 1) out.push(n);
        else if (out[out.length - 1] !== '…') out.push('…');
    }
    return out;
}

const STATUS_STYLES = {
    new: 'bg-sky-50 dark:bg-sky-900/30 text-sky-700 dark:text-sky-300',
    paid: 'bg-emerald-50 dark:bg-emerald-900/30 text-emerald-700 dark:text-emerald-300',
    cancelled: 'bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400',
    refunded: 'bg-amber-50 dark:bg-amber-900/30 text-amber-700 dark:text-amber-300',
    sent: 'bg-indigo-50 dark:bg-indigo-900/30 text-indigo-700 dark:text-indigo-300',
    shipping_submitted: 'bg-violet-50 dark:bg-violet-900/30 text-violet-700 dark:text-violet-300',
    shipping_complete: 'bg-emerald-50 dark:bg-emerald-900/30 text-emerald-700 dark:text-emerald-300',
};

const STATUS_LABELS = {
    new: 'New',
    paid: 'Paid',
    cancelled: 'Cancelled',
    refunded: 'Refunded',
    sent: 'Sent',
    shipping_submitted: 'Shipping submitted',
    shipping_complete: 'Shipping complete',
};

const PARTIAL_REFUND_MARKETPLACES = new Set(['lasoo', 'reverb', 'mydeal']);

function supportsPartialRefund(marketplaceCode) {
    return PARTIAL_REFUND_MARKETPLACES.has(String(marketplaceCode || '').toLowerCase());
}

function refundPreviewCents(totalCents, percent) {
    const total = Number(totalCents);
    const pct = Number(percent);
    if (!Number.isFinite(total) || total <= 0 || !Number.isFinite(pct) || pct <= 0 || pct >= 100) return null;
    return Math.round((total * pct) / 100);
}

function money(cents, currency = 'AUD') {
    if (cents == null || Number.isNaN(Number(cents))) return '—';
    try {
        return new Intl.NumberFormat(undefined, {
            style: 'currency',
            currency: currency || 'AUD',
        }).format(Number(cents) / 100);
    } catch {
        return `$${(Number(cents) / 100).toFixed(2)}`;
    }
}

const MYDEAL_TZ = 'Australia/Sydney';
const US_TZ = 'America/New_York';

const US_FILTER_OPTIONS = Object.entries(US_FILTERS);

// ---- Status filter for auto-buy stores: what the bots (or the user) did with each order ----

/** Buying state: not_checked / checking / buyable / blocked / queued / purchasing / purchased / failed. */
function buyingState(o) {
    const pc = o.purchase_check;
    if (!pc) return 'not_checked';
    if (['queued', 'purchasing', 'purchased', 'failed'].includes(pc.purchase_status)) return pc.purchase_status;
    return pc.status || 'not_checked';
}
const hasVendorNumber = (o) => {
    const n = (o.purchase_check?.vendor_order_number || '').trim();
    return !!n && !/UNREAD/i.test(n);
};
const currentTracking = (o) => o.tracking?.current || [];
/** Tracking state of a purchased order: has / not_shipped / failed / not_checked. */
function trackingState(o) {
    if (buyingState(o) !== 'purchased') return '';
    if (currentTracking(o).length) return 'has';
    const s = o.tracking?.status;
    if (s === 'not_shipped' || s === 'partly') return 'not_shipped';
    if (s === 'failed' || s === 'cancelled') return 'failed';
    return 'not_checked';
}
/** Marketplace upload of an order's tracking: done (bot or by you) / failed / not (has tracking, not uploaded). */
function uploadState(o) {
    const rows = currentTracking(o);
    if (!rows.length) return '';
    if (rows.some((r) => ['manual', 'verified', 'already'].includes(r.upload_status))) return 'done';
    if (rows.some((r) => ['failed', 'not_verified'].includes(r.upload_status))) return 'failed';
    return 'not';
}
const live = (o) => !o.is_history;
const VIEW_KEY = 'ordersView';
/** Status text in the Sheet view: what the bots did, else the marketplace status. */
function sheetStatus(o) {
    if (o.purchase_check) {
        const s = buyingState(o);
        return BOT_FILTERS[`buy:${s}`]?.label.replace(/ \(.*\)$/, '') || s;
    }
    return STATUS_LABELS[o.status] || o.status || '';
}
const BOT_FILTERS = {
    'buy:not_checked': { group: 'Buying', label: 'Not checked', match: (o) => live(o) && buyingState(o) === 'not_checked' },
    'buy:checking': { group: 'Buying', label: 'Checking', match: (o) => live(o) && buyingState(o) === 'checking' },
    'buy:buyable': { group: 'Buying', label: 'Ready to buy', match: (o) => live(o) && buyingState(o) === 'buyable' },
    'buy:blocked': { group: 'Buying', label: 'Blocked (loss, stock, mapping…)', match: (o) => live(o) && buyingState(o) === 'blocked' },
    'buy:queued': { group: 'Buying', label: 'Waiting for laptop', match: (o) => live(o) && buyingState(o) === 'queued' },
    'buy:purchasing': { group: 'Buying', label: 'Buying', match: (o) => live(o) && buyingState(o) === 'purchasing' },
    'buy:purchased': { group: 'Buying', label: 'Purchased', match: (o) => live(o) && buyingState(o) === 'purchased' },
    'buy:no_number': { group: 'Buying', label: 'Purchased – no order ID', match: (o) => live(o) && buyingState(o) === 'purchased' && !hasVendorNumber(o) },
    'buy:failed': { group: 'Buying', label: 'Purchase failed', match: (o) => live(o) && buyingState(o) === 'failed' },
    'trk:not_checked': { group: 'Tracking', label: 'Tracking not checked yet', match: (o) => live(o) && trackingState(o) === 'not_checked' },
    'trk:not_shipped': { group: 'Tracking', label: 'Not shipped', match: (o) => live(o) && trackingState(o) === 'not_shipped' },
    'trk:has': { group: 'Tracking', label: 'Has tracking', match: (o) => live(o) && trackingState(o) === 'has' },
    'trk:failed': { group: 'Tracking', label: "Couldn't read tracking", match: (o) => live(o) && trackingState(o) === 'failed' },
    'up:not': { group: 'Marketplace upload', label: 'Tracking not uploaded yet', match: (o) => live(o) && uploadState(o) === 'not' },
    'up:done': { group: 'Marketplace upload', label: 'Uploaded (bot or by you)', match: (o) => live(o) && uploadState(o) === 'done' },
    'up:failed': { group: 'Marketplace upload', label: 'Upload failed', match: (o) => live(o) && uploadState(o) === 'failed' },
    history: { group: 'History', label: 'History orders', match: (o) => !!o.is_history },
};

/** Every filter that is worked out on this page: the US stores' four statuses and the other stores' bot filters. */
const PAGE_FILTERS = { ...BOT_FILTERS, ...US_FILTERS };
const usSheetStatus = (o) => usStatus(o).label;

const BUNNINGS_FALLBACK_CARRIERS = [
    { code: 'AUSPOST', name: 'Australia Post' },
    { code: 'STARTRACK', name: 'StarTrack' },
    { code: 'TNT', name: 'TNT' },
    { code: 'DHL', name: 'DHL' },
    { code: 'FEDEX', name: 'FedEx' },
    { code: 'UPS', name: 'UPS' },
    { code: 'ARAMEX', name: 'Aramex' },
    { code: 'COURIERSPLEASE', name: 'Couriers Please' },
    { code: 'SENDLE', name: 'Sendle' },
];

// Used only if Reverb's live provider list cannot be loaded (same list as the backend fallback).
const REVERB_FALLBACK_CARRIERS = [
    'USPS', 'UPS', 'FedEx', 'DHL', 'DHL Express', 'Australia Post', 'Canada Post', 'Royal Mail', 'Other',
].map((name) => ({ code: name, name }));

const MYDEAL_CARRIERS = [
    { value: 'Australia Post', label: 'Australia Post', requiresTracking: true },
    { value: 'Couriers Please', label: 'Couriers Please', requiresTracking: true },
    { value: 'StarTrack', label: 'StarTrack', requiresTracking: true },
    { value: 'Toll', label: 'Toll', requiresTracking: true },
    { value: 'TNT', label: 'TNT', requiresTracking: true },
    { value: 'Allied Express', label: 'Allied Express', requiresTracking: true },
    { value: 'Fastway', label: 'Fastway', requiresTracking: true },
    { value: 'Hunter Express', label: 'Hunter Express', requiresTracking: true },
    { value: 'Direct Couriers', label: 'Direct Couriers', requiresTracking: true },
    { value: 'Sendle', label: 'Sendle', requiresTracking: true },
    { value: 'Aramex', label: 'Aramex', requiresTracking: true },
    { value: 'DHL', label: 'DHL', requiresTracking: true },
    { value: 'Border Express', label: 'Border Express', requiresTracking: true },
    { value: 'Click and Collect', label: 'Click and Collect', requiresTracking: false },
    { value: 'Other', label: 'Other', requiresTracking: true, customName: true },
];

function mydealCarrier(value) {
    return MYDEAL_CARRIERS.find((c) => c.value === value) || null;
}

/** Order imported from a Kogan / BigW orders file: no marketplace API to ship, refund or cancel through. */
function isFileOrder(o) {
    return o?.raw_response_json?.source === 'order_file';
}

/** ``timeZone``: the store's own time (US stores and MyDeal), whatever the clock of this computer; else this computer's. */
function formatDate(value, timeZone) {
    if (!value) return '—';
    const us = timeZone === US_TZ;
    const locale = us ? 'en-US' : timeZone ? 'en-AU' : undefined;
    // Order files (Kogan / BigW) give a day only: show that day, not midnight UTC in local time.
    const dayOnly = typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.exec(value);
    if (dayOnly) {
        const [y, m, day] = value.split('-').map(Number);
        return new Date(y, m - 1, day).toLocaleDateString(locale, {
            year: 'numeric', month: 'short', day: 'numeric',
        });
    }
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    const opts = {
        year: 'numeric', month: 'short', day: 'numeric',
        hour: '2-digit', minute: '2-digit',
    };
    if (timeZone) opts.timeZone = timeZone;
    if (us) opts.timeZoneName = 'short';
    return d.toLocaleString(locale, opts);
}

/** Marketplace purchase time. Falls back to when the row was saved. */
function orderSortTime(order) {
    const raw = order?.details?.dates?.orderedAt || order?.created_at;
    const t = raw ? new Date(raw).getTime() : NaN;
    return Number.isNaN(t) ? 0 : t;
}

/** Newest order date first; the same date falls back to the newest import. */
function compareOrdersNewestFirst(a, b) {
    const diff = orderSortTime(b) - orderSortTime(a);
    if (diff !== 0) return diff;
    return (new Date(b?.created_at).getTime() || 0) - (new Date(a?.created_at).getTime() || 0);
}

function orderDetails(order) {
    return order?.details || {};
}

function customerName(order) {
    const c = orderDetails(order).customer || order.customer_info_json || {};
    const name = [c.firstName || c.first_name, c.lastName || c.last_name].filter(Boolean).join(' ');
    return name || c.name || c.email || '—';
}

function itemsSummary(order) {
    const items = orderDetails(order).lineItems || order.line_items_json;
    if (!Array.isArray(items) || items.length === 0) return '—';
    const count = items.reduce((sum, it) => sum + (Number(it?.quantity ?? it?.qty) || 1), 0);
    return `${count} item${count !== 1 ? 's' : ''}`;
}

/** Unique vendor/source URLs for the top orders list column. */
function sourceLinks(order) {
    // Auto Purchasing orders: the vendor page of each line, from the catalog mapping found by the check.
    const checked = order?.purchase_check?.lines || [];
    const checkLinks = [...new Set(checked.map((l) => (l?.vendor_url || '').trim()).filter(Boolean))];
    // With items typed by the user (Add alternative) the listing's own link may not be what is bought.
    if (checkLinks.length > 0 && checked.some((l) => l?.linked)) return checkLinks;
    const fromDetails = orderDetails(order).sourceLinks;
    if (Array.isArray(fromDetails) && fromDetails.length > 0) {
        return fromDetails.filter(Boolean);
    }
    if (checkLinks.length > 0) return checkLinks;
    const items = orderDetails(order).lineItems || [];
    const seen = new Set();
    const links = [];
    for (const it of items) {
        const url = (it?.vendorUrl || it?.vendor_url || '').trim();
        if (url && !seen.has(url)) {
            seen.add(url);
            links.push(url);
        }
    }
    return links;
}

/** Vendor name for a source link (from the Auto Purchasing check), else "Source". */
function sourceLabel(order, url) {
    const line = (order?.purchase_check?.lines || []).find((l) => (l?.vendor_url || '').trim() === url);
    return line?.vendor_name || line?.vendor_code || 'Source';
}

function SourceLinkCell({ order }) {
    const links = sourceLinks(order);
    if (links.length === 0) {
        return <span className="text-slate-400">—</span>;
    }
    // Every link gets its own line with the vendor name; the same vendor twice is numbered (AmazonAU 2).
    const visible = links.slice(0, 3);
    const seen = {};
    const rows = visible.map((url) => {
        const name = sourceLabel(order, url);
        seen[name] = (seen[name] || 0) + 1;
        const line = (order?.purchase_check?.lines || []).find((l) => (l?.vendor_url || '').trim() === url);
        return { url, name, n: seen[name], sku: line?.sku || '' };
    });
    const repeated = new Set(rows.filter((r) => r.n > 1).map((r) => r.name));
    return (
        <div className="min-w-0 space-y-0.5">
            {rows.map(({ url, name, n, sku }) => {
                const label = repeated.has(name) ? `${name} ${n}` : name;
                return (
                    <a key={url} href={url} target="_blank" rel="noreferrer" title={[label, sku, url].filter(Boolean).join(' · ')}
                        className="flex items-center gap-1 text-accent-600 hover:underline dark:text-accent-400">
                        <ExternalLink className="hidden h-3.5 w-3.5 shrink-0 @min-[73rem]/orders:block" />
                        <span className="truncate">{label}</span>
                    </a>
                );
            })}
            {links.length > visible.length && (
                <p className="text-xs text-slate-500 dark:text-slate-400" title={links.slice(visible.length).join('\n')}>
                    +{links.length - visible.length} more
                </p>
            )}
        </div>
    );
}

function formatAddress(addr) {
    if (!addr || typeof addr !== 'object') return null;
    const lines = [
        addr.company,
        addr.line1,
        addr.line2,
        [addr.city, addr.state, addr.postcode].filter(Boolean).join(' '),
        addr.country,
    ].filter(Boolean);
    return lines.length ? lines : null;
}

function addressSearchParts(addr) {
    if (!addr || typeof addr !== 'object') return [];
    return [
        addr.company,
        addr.name,
        addr.firstName || addr.first_name,
        addr.lastName || addr.last_name,
        addr.line1,
        addr.line2,
        addr.city,
        addr.state,
        addr.postcode,
        addr.country,
        addr.phone,
        addr.email,
    ];
}

function digitsOnly(value) {
    return String(value || '').replace(/\D/g, '');
}

/** Drop a trunk prefix so 0412… and +61 412… compare as the same number. */
function significantDigits(value) {
    return digitsOnly(value).replace(/^0+/, '');
}

function phoneFieldsMatch(query, phones) {
    const queryDigits = significantDigits(query);
    if (queryDigits.length < 6) return false;
    return phones.some((phone) => {
        const stored = significantDigits(phone);
        if (stored.length < 6) return false;
        return stored.includes(queryDigits) || queryDigits.includes(stored);
    });
}

/** Match a free-text query against customer, address, order ids, title, and SKU. */
function orderMatchesCustomerSearch(order, rawQuery) {
    const query = String(rawQuery || '').trim().toLowerCase();
    if (!query) return true;
    const d = orderDetails(order);
    const customer = d.customer || order.customer_info_json || {};
    const addresses = [
        d.shippingAddress,
        d.billingAddress,
        d.shipping?.address,
        customer.shippingAddress,
        customer.billingAddress,
    ];
    const items = Array.isArray(d.lineItems) ? d.lineItems : (order.line_items_json || []);
    const parts = [
        customer.firstName,
        customer.first_name,
        customer.lastName,
        customer.last_name,
        customer.name,
        customer.email,
        customer.phone,
        order.invoice_number,
        order.external_order_key,
        ...addresses.flatMap(addressSearchParts),
        ...items.flatMap((it) => [
            it?.title,
            it?.name,
            it?.marketplaceSku,
            it?.sku,
            it?.externalVariantKey,
            it?.variantKey,
        ]),
    ];
    const haystack = parts.filter((part) => part != null && String(part).trim() !== '').join(' ').toLowerCase();
    if (haystack.includes(query)) return true;
    const phones = [customer.phone, ...addresses.map((addr) => addr?.phone)];
    return phoneFieldsMatch(query, phones);
}

function ShippingModal({ open, onClose, onSubmit, order, loading, marketplaceCode = '', storeId = '' }) {
    const [form, setForm] = useState({
        tracking_number: '', carrier: '', carrier_other: '', tracking_url: '', shipped_date: '',
    });
    const [error, setError] = useState('');
    const isMydeal = (marketplaceCode || '').toLowerCase() === 'mydeal';
    const isBunnings = (marketplaceCode || '').toLowerCase() === 'bunnings';
    const isReverb = (marketplaceCode || '').toLowerCase() === 'reverb';
    // Bunnings and Reverb only accept their own carrier names, so both use a list.
    const usesCarrierList = isBunnings || isReverb;
    const fallbackCarriers = isReverb ? REVERB_FALLBACK_CARRIERS : BUNNINGS_FALLBACK_CARRIERS;
    const [carrierList, setCarrierList] = useState(fallbackCarriers);
    const selectedCarrier = isMydeal ? mydealCarrier(form.carrier) : null;
    const needsTracking = isMydeal ? selectedCarrier?.requiresTracking !== false : true;
    const needsCustomName = Boolean(selectedCarrier?.customName);

    useEffect(() => {
        if (open) {
            setForm({ tracking_number: '', carrier: '', carrier_other: '', tracking_url: '', shipped_date: '' });
            setError('');
        }
    }, [open]);

    useEffect(() => {
        if (!open || !usesCarrierList || !storeId) {
            return undefined;
        }
        let cancelled = false;
        const fallback = isReverb ? REVERB_FALLBACK_CARRIERS : BUNNINGS_FALLBACK_CARRIERS;
        setCarrierList(fallback);
        (isReverb ? getReverbShippingProviders(storeId) : getBunningsCarriers(storeId))
            .then((res) => {
                const list = Array.isArray(res.data?.carriers) ? res.data.carriers : [];
                const rows = list
                    .map((row) => ({
                        code: String(row.code || '').trim(),
                        name: String(row.name || row.code || '').trim(),
                    }))
                    .filter((row) => row.code);
                if (!cancelled) {
                    setCarrierList(rows.length ? rows : fallback);
                }
            })
            .catch(() => {
                if (!cancelled) setCarrierList(fallback);
            });
        return () => {
            cancelled = true;
        };
    }, [open, usesCarrierList, isReverb, storeId]);

    if (!open) return null;

    const handleSubmit = (e) => {
        e.preventDefault();
        if (isMydeal) {
            if (!form.carrier) {
                setError('Select a carrier.');
                return;
            }
            let carrier = form.carrier;
            if (needsCustomName) {
                carrier = form.carrier_other.trim();
                if (!carrier) {
                    setError('Enter the carrier name.');
                    return;
                }
            }
            if (needsTracking && !form.tracking_number.trim()) {
                setError('Tracking number is required for this carrier.');
                return;
            }
            onSubmit({
                tracking_number: form.tracking_number.trim(),
                carrier,
                tracking_url: '',
                shipped_date: form.shipped_date,
            });
            return;
        }
        if (!form.tracking_number.trim() || !form.carrier.trim()) {
            setError('Tracking number and carrier are required.');
            return;
        }
        onSubmit(form);
    };

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div
                className="relative w-full max-w-md overflow-hidden rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl"
                onClick={(e) => e.stopPropagation()}
            >
                <div className="flex items-center justify-between border-b border-slate-200 dark:border-slate-700 px-6 py-4">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                        Submit shipping — {order?.invoice_number || order?.external_order_key}
                    </h2>
                    <button type="button" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={onClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>
                <form onSubmit={handleSubmit} className="space-y-4 px-6 py-4">
                    {error && (
                        <div className="rounded-lg border border-rose-200 dark:border-rose-800 bg-rose-50 dark:bg-rose-900/20 px-4 py-3 text-sm text-rose-700 dark:text-rose-300">
                            {error}
                        </div>
                    )}
                    {isMydeal ? (
                        <>
                            <Select
                                label="Carrier"
                                required
                                value={form.carrier}
                                onChange={(e) => setForm((f) => ({ ...f, carrier: e.target.value, carrier_other: '' }))}
                                options={[
                                    { value: '', label: 'Select carrier' },
                                    ...MYDEAL_CARRIERS.map((c) => ({ value: c.value, label: c.label })),
                                ]}
                            />
                            {needsCustomName && (
                                <Input
                                    label="Carrier name"
                                    placeholder="Carrier used for this shipment"
                                    value={form.carrier_other}
                                    onChange={(e) => setForm((f) => ({ ...f, carrier_other: e.target.value }))}
                                    required
                                />
                            )}
                            {form.carrier && needsTracking && (
                                <Input
                                    label="Tracking number"
                                    value={form.tracking_number}
                                    onChange={(e) => setForm((f) => ({ ...f, tracking_number: e.target.value }))}
                                    required
                                />
                            )}
                            {form.carrier && !needsTracking && (
                                <Input
                                    label="Tracking number (optional)"
                                    value={form.tracking_number}
                                    onChange={(e) => setForm((f) => ({ ...f, tracking_number: e.target.value }))}
                                />
                            )}
                            {form.carrier && (
                                <Input
                                    label="Shipped date (optional)"
                                    type="date"
                                    value={form.shipped_date}
                                    onChange={(e) => setForm((f) => ({ ...f, shipped_date: e.target.value }))}
                                />
                            )}
                        </>
                    ) : (
                        <>
                            <Input
                                label="Tracking number"
                                value={form.tracking_number}
                                onChange={(e) => setForm((f) => ({ ...f, tracking_number: e.target.value }))}
                                required
                            />
                            {usesCarrierList ? (
                                <Select
                                    label="Carrier"
                                    required
                                    value={form.carrier}
                                    onChange={(e) => setForm((f) => ({ ...f, carrier: e.target.value }))}
                                    options={[
                                        { value: '', label: 'Select carrier' },
                                        ...carrierList.map((c) => ({
                                            value: c.code,
                                            label: c.name && c.name !== c.code ? `${c.name} (${c.code})` : c.code,
                                        })),
                                    ]}
                                />
                            ) : (
                                <Input
                                    label="Carrier"
                                    placeholder="e.g. Australia Post"
                                    value={form.carrier}
                                    onChange={(e) => setForm((f) => ({ ...f, carrier: e.target.value }))}
                                    required
                                />
                            )}
                            {isReverb ? (
                                <p className="text-xs text-slate-500 dark:text-slate-400">
                                    Reverb marks the order shipped and emails the buyer the tracking number.
                                </p>
                            ) : (
                                <>
                                    <Input
                                        label="Tracking URL (optional)"
                                        value={form.tracking_url}
                                        onChange={(e) => setForm((f) => ({ ...f, tracking_url: e.target.value }))}
                                    />
                                    <Input
                                        label="Shipped date (optional)"
                                        type="date"
                                        value={form.shipped_date}
                                        onChange={(e) => setForm((f) => ({ ...f, shipped_date: e.target.value }))}
                                    />
                                </>
                            )}
                        </>
                    )}
                    <div className="flex justify-end gap-2 pt-2">
                        <Button variant="secondary" type="button" onClick={onClose} disabled={loading}>
                            Cancel
                        </Button>
                        <Button variant="primary" type="submit" disabled={loading}>
                            {loading ? 'Sending…' : 'Send to marketplace'}
                        </Button>
                    </div>
                </form>
            </div>
        </div>
    );
}

function CancelOrderModal({ open, onClose, onSubmit, order, loading, storeId }) {
    const [reason, setReason] = useState('');
    const [otherReason, setOtherReason] = useState('');
    const [reasons, setReasons] = useState([]);
    const [reasonsLoading, setReasonsLoading] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        if (!open || !storeId) return;
        setError('');
        setOtherReason('');
        setReasonsLoading(true);
        getOrderCancelReasons(storeId)
            .then((res) => {
                const list = Array.isArray(res.data?.reasons) ? res.data.reasons : [];
                setReasons(list);
                setReason(list[0]?.value || '');
            })
            .catch(() => {
                setReasons([{ value: 'Out of stock', label: 'Out of stock' }, { value: 'Other', label: 'Other' }]);
                setReason('Out of stock');
                setError('Could not load marketplace reasons; using defaults.');
            })
            .finally(() => setReasonsLoading(false));
    }, [open, storeId]);

    if (!open) return null;

    const handleSubmit = (e) => {
        e.preventDefault();
        const selected = reason.trim();
        if (!selected) {
            setError('Please select a cancellation reason.');
            return;
        }
        const text = selected === 'Other' ? otherReason.trim() : selected;
        if (!text) {
            setError(selected === 'Other' ? 'Please enter a reason.' : 'Please select a cancellation reason.');
            return;
        }
        onSubmit({ reason: text });
    };

    const reasonOptions = [
        { value: '', label: reasonsLoading ? 'Loading reasons…' : 'Select a reason' },
        ...reasons.map((r) => ({ value: r.value, label: r.label || r.value })),
    ];

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div
                className="relative w-full max-w-md overflow-hidden rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl"
                onClick={(e) => e.stopPropagation()}
            >
                <div className="flex items-center justify-between border-b border-slate-200 dark:border-slate-700 px-6 py-4">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                        Cancel order — {order?.invoice_number || order?.external_order_key}
                    </h2>
                    <button type="button" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={onClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>
                <form onSubmit={handleSubmit} className="space-y-4 px-6 py-4">
                    {error && (
                        <div className="rounded-lg border border-rose-200 dark:border-rose-800 bg-rose-50 dark:bg-rose-900/20 px-4 py-3 text-sm text-rose-700 dark:text-rose-300">
                            {error}
                        </div>
                    )}
                    <p className="text-sm text-slate-600 dark:text-slate-400">
                        This marks the order cancelled here and requests a cancel/refund on the marketplace.
                        Choose a reason from the marketplace list.
                    </p>
                    <Select
                        label="Reason"
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                        options={reasonOptions}
                        disabled={reasonsLoading || loading}
                        required
                    />
                    {reason === 'Other' && (
                        <Input
                            label="Other reason"
                            value={otherReason}
                            onChange={(e) => setOtherReason(e.target.value)}
                            placeholder="Describe the reason"
                            required
                        />
                    )}
                    <div className="flex justify-end gap-2 pt-2">
                        <Button variant="secondary" type="button" onClick={onClose} disabled={loading}>
                            Keep order
                        </Button>
                        <Button variant="danger" type="submit" disabled={loading || reasonsLoading || !reason}>
                            {loading ? 'Cancelling…' : 'Cancel order'}
                        </Button>
                    </div>
                </form>
            </div>
        </div>
    );
}

function PartialRefundModal({ open, order, storeId, marketplaceCode, onClose, onSubmit, loading }) {
    const allowPartial = supportsPartialRefund(marketplaceCode);
    const [refundType, setRefundType] = useState(allowPartial ? 'partial' : 'full');
    const [percent, setPercent] = useState('15');
    const [reason, setReason] = useState('');
    const [otherReason, setOtherReason] = useState('');
    const [note, setNote] = useState('');
    const [reasons, setReasons] = useState([]);
    const [reasonsLoading, setReasonsLoading] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        if (!open || !storeId) return;
        setError('');
        setOtherReason('');
        setNote('');
        setPercent('15');
        setRefundType(allowPartial ? 'partial' : 'full');
        setReasonsLoading(true);
        getOrderCancelReasons(storeId)
            .then((res) => {
                const list = Array.isArray(res.data?.reasons) ? res.data.reasons : [];
                setReasons(list);
                setReason(list[0]?.value || '');
            })
            .catch(() => {
                setReasons([{ value: 'Other', label: 'Other' }]);
                setReason('Other');
                setError('Could not load marketplace reasons; using defaults.');
            })
            .finally(() => setReasonsLoading(false));
    }, [open, storeId, allowPartial]);

    if (!open) return null;

    const isPartial = refundType === 'partial';
    const currency = order?.details?.totals?.currency || 'AUD';
    const totalCents = order?.details?.totals?.totalCents ?? order?.total_amount_cents;
    const already = Number(order?.refunded_amount_cents) || 0;
    const preview = refundPreviewCents(totalCents, percent);
    const remaining = Number(totalCents) - already;
    const fullAmount = Number.isFinite(remaining) ? Math.max(remaining, 0) : null;
    const isMydeal = String(marketplaceCode || '').toLowerCase() === 'mydeal';
    const typeOptions = allowPartial
        ? [
            { value: 'partial', label: 'Partial refund' },
            { value: 'full', label: 'Full refund' },
        ]
        : [{ value: 'full', label: 'Full refund' }];

    const handleSubmit = (e) => {
        e.preventDefault();
        const selected = reason.trim();
        if (!selected) {
            setError('Please select a reason.');
            return;
        }
        const text = selected === 'Other' ? otherReason.trim() : selected;
        if (!text) {
            setError(selected === 'Other' ? 'Please enter a reason.' : 'Please select a reason.');
            return;
        }
        if (!isPartial) {
            if (order?.status === 'shipping_complete') {
                setError('This order is already delivered. A full refund is not available from here.');
                return;
            }
            onSubmit({ refundType: 'full', reason: text, note: note.trim() });
            return;
        }
        const pct = Number(percent);
        if (!Number.isFinite(pct) || pct <= 0 || pct >= 100) {
            setError('Enter a percent greater than 0 and less than 100.');
            return;
        }
        if (preview == null || preview <= 0) {
            setError('That percent rounds to 0.00. Choose a larger percent.');
            return;
        }
        if (preview >= remaining) {
            setError('That percent would refund the rest of the order. Choose Full refund instead.');
            return;
        }
        onSubmit({ refundType: 'partial', percent: percent.trim(), reason: text, note: note.trim() });
    };

    const reasonOptions = [
        { value: '', label: reasonsLoading ? 'Loading reasons…' : 'Select a reason' },
        ...reasons.map((r) => ({ value: r.value, label: r.label || r.value })),
    ];

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div
                className="relative w-full max-w-md overflow-hidden rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl"
                onClick={(e) => e.stopPropagation()}
            >
                <div className="flex items-center justify-between border-b border-slate-200 dark:border-slate-700 px-6 py-4">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                        Refund — {order?.invoice_number || order?.external_order_key}
                    </h2>
                    <button type="button" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={onClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>
                <form onSubmit={handleSubmit} className="space-y-4 px-6 py-4">
                    {error && (
                        <div className="rounded-lg border border-rose-200 dark:border-rose-800 bg-rose-50 dark:bg-rose-900/20 px-4 py-3 text-sm text-rose-700 dark:text-rose-300">
                            {error}
                        </div>
                    )}
                    <Select
                        label="Refund type"
                        value={refundType}
                        onChange={(e) => {
                            setRefundType(e.target.value);
                            setError('');
                        }}
                        options={typeOptions}
                        disabled={loading || !allowPartial}
                    />
                    <p className="text-sm text-slate-600 dark:text-slate-400">
                        {isPartial
                            ? `Refunds a portion of the order total (${money(totalCents, currency)}). The order stays open.`
                            : `Refunds the remaining order total (${money(fullAmount, currency)}) and marks the order cancelled.`}
                        {isPartial && isMydeal ? ' MyDeal accepts a partial refund after the order is shipped.' : ''}
                    </p>
                    {isPartial && (
                        <Input
                            label="Percent of order"
                            type="number"
                            min="0.01"
                            max="99.99"
                            step="0.01"
                            value={percent}
                            onChange={(e) => setPercent(e.target.value)}
                            required
                            disabled={loading}
                        />
                    )}
                    <p className="text-sm text-slate-700 dark:text-slate-300">
                        Refund amount: {isPartial
                            ? (preview == null ? '—' : money(preview, currency))
                            : money(fullAmount, currency)}
                        {already > 0 ? ` · already refunded ${money(already, currency)}` : ''}
                    </p>
                    <Select
                        label="Reason"
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                        options={reasonOptions}
                        disabled={reasonsLoading || loading}
                        required
                    />
                    {reason === 'Other' && (
                        <Input
                            label="Other reason"
                            value={otherReason}
                            onChange={(e) => setOtherReason(e.target.value)}
                            placeholder="Describe the reason"
                            required
                        />
                    )}
                    <Input
                        label="Note"
                        value={note}
                        onChange={(e) => setNote(e.target.value)}
                        placeholder="Optional note for the marketplace"
                        disabled={loading}
                    />
                    <div className="flex justify-end gap-2 pt-2">
                        <Button variant="secondary" type="button" onClick={onClose} disabled={loading}>
                            Keep order
                        </Button>
                        <Button
                            type="submit"
                            variant={isPartial ? 'primary' : 'danger'}
                            disabled={loading || reasonsLoading || !reason || (isPartial && preview == null)}
                        >
                            {loading ? 'Refunding…' : isPartial ? 'Refund portion' : 'Refund full amount'}
                        </Button>
                    </div>
                </form>
            </div>
        </div>
    );
}

function DetailSection({ title, children, className = '', align = 'left' }) {
    return (
        <div className={`${className} ${align === 'right' ? 'text-right' : ''}`}>
            <p
                className={`mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400 ${
                    align === 'right' ? 'text-right' : ''
                }`}
            >
                {title}
            </p>
            <div className={`text-sm text-slate-700 dark:text-slate-300 ${align === 'right' ? 'text-right' : ''}`}>
                {children}
            </div>
        </div>
    );
}

function InfoCard({ title, children }) {
    return (
        <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900/60 p-3.5 h-full">
            <p className="mb-2.5 text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
                {title}
            </p>
            <div className="text-sm text-slate-700 dark:text-slate-300">{children}</div>
        </div>
    );
}

function InfoRow({ label, children }) {
    return (
        <div className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)] gap-x-3 gap-y-0.5 items-baseline">
            <dt className="text-slate-500 dark:text-slate-400">{label}</dt>
            <dd className="text-right font-medium text-slate-900 dark:text-slate-100 wrap-break-word">{children}</dd>
        </div>
    );
}

function OrderDetailPanel({ order, onOpenTicket, orderIdLabel = 'Invoice', dateTimeZone, onRecheck, recheckingId, onProcess, onForce, processingId, onStop, stoppingId, onSaveVendorNumber, savingVendorNumberId, onRecheckOrderId, recheckingOrderIdId, onReplaceTracking, onUploadTracking, uploadingTrackingId, onMarkPurchased, markingPurchasedId, onMarkUploaded, markingUploadedId, markButton = false, itemIdButton = null }) {
    const d = orderDetails(order);
    const customer = d.customer || {};
    const shippingAddr = formatAddress(d.shippingAddress);
    const billingAddr = formatAddress(d.billingAddress);
    const marketplaceShip = d.shipping || {};
    const marketplaceShipAddr = formatAddress(marketplaceShip.address);
    const totals = d.totals || {};
    const currency = totals.currency || 'AUD';
    const lineItems = Array.isArray(d.lineItems) ? d.lineItems : [];
    const dates = d.dates || {};

    return (
        <div className="@container/details space-y-4 wrap-anywhere">
            {order.is_history && (
                <p className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600 dark:border-slate-700 dark:bg-slate-800/40 dark:text-slate-300">
                    History order (uploaded with Upload order history). Kept for the record; no bot checks, buys, tracks or uploads it.
                </p>
            )}
            {!order.is_history && onRecheck && (
                <PurchaseCheckPanel
                    check={order.purchase_check}
                    onRecheck={() => onRecheck(order)}
                    rechecking={recheckingId === order.id}
                    onProcess={onProcess ? () => onProcess(order) : null}
                    onForce={onForce ? () => onForce(order) : null}
                    processing={processingId === order.id}
                    onStop={onStop ? () => onStop(order) : null}
                    stopping={stoppingId === order.id}
                    onSaveVendorNumber={onSaveVendorNumber ? (n) => onSaveVendorNumber(order, n) : null}
                    savingVendorNumber={savingVendorNumberId === order.id}
                    onRecheckOrderId={onRecheckOrderId ? () => onRecheckOrderId(order) : null}
                    recheckingOrderId={recheckingOrderIdId === order.id}
                    onMarkPurchased={onMarkPurchased && !['cancelled', 'refunded'].includes(order.status) ? (n) => onMarkPurchased(order, n) : null}
                    markingPurchased={markingPurchasedId === order.id}
                    itemIdButton={itemIdButton}
                />
            )}
            <div className="grid grid-cols-1 gap-3 @min-[36rem]/details:grid-cols-2 @min-[60rem]/details:grid-cols-3">
                <InfoCard title="Customer">
                    <p className="font-medium text-slate-900 dark:text-slate-100">{customerName(order)}</p>
                    {customer.email && (
                        <p className="mt-1.5 flex items-center gap-1.5 text-slate-600 dark:text-slate-400">
                            <Mail className="h-3.5 w-3.5 shrink-0" />
                            <a href={`mailto:${customer.email}`} className="hover:underline truncate">{customer.email}</a>
                        </p>
                    )}
                    {customer.phone && (
                        <p className="mt-1 flex items-center gap-1.5 text-slate-600 dark:text-slate-400">
                            <Phone className="h-3.5 w-3.5 shrink-0" />
                            <a href={`tel:${customer.phone}`} className="hover:underline">{customer.phone}</a>
                        </p>
                    )}
                    {!customer.email && !customer.phone && customerName(order) === '—' && (
                        <p className="text-slate-500 dark:text-slate-400">No customer details from the marketplace.</p>
                    )}
                </InfoCard>

                <InfoCard title="Shipping address">
                    {(shippingAddr || marketplaceShipAddr) ? (
                        <div className="flex gap-1.5">
                            <MapPin className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" />
                            <div className="space-y-0.5">
                                {(shippingAddr || marketplaceShipAddr).map((line) => (
                                    <p key={line}>{line}</p>
                                ))}
                            </div>
                        </div>
                    ) : (
                        <p className="text-slate-500 dark:text-slate-400">No shipping address.</p>
                    )}
                    {dates.shipBy && (
                        <p className="mt-2.5 flex items-center gap-1.5">
                            <Truck className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                            {shipByText(order) !== 'Ship today' && <span className="text-slate-500 dark:text-slate-400">Ship by</span>}
                            <span className="font-medium text-slate-900 dark:text-slate-100">{shipByText(order)}</span>
                        </p>
                    )}
                </InfoCard>

                <InfoCard title="Order info">
                    <dl className="space-y-1.5">
                        <InfoRow label={orderIdLabel}>{order.invoice_number || '—'}</InfoRow>
                        <InfoRow label="Order key">
                            <span className="font-mono text-xs">{order.external_order_key || '—'}</span>
                        </InfoRow>
                        <InfoRow label="Ordered">{formatDate(placedAt(order, dateTimeZone === US_TZ), dateTimeZone)}</InfoRow>
                        {dates.paidAt && (
                            <InfoRow label="Paid">{formatDate(dates.paidAt, dateTimeZone)}</InfoRow>
                        )}
                        {d.marketplaceStatus && (
                            <InfoRow label="Marketplace status">
                                <span className="capitalize">{String(d.marketplaceStatus)}</span>
                            </InfoRow>
                        )}
                        {order.shopify_admin_url && (
                            <InfoRow label="Shopify">
                                <a
                                    href={order.shopify_admin_url}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="inline-flex items-center gap-1 text-accent-600 hover:underline dark:text-accent-400"
                                >
                                    <ExternalLink className="h-3.5 w-3.5 shrink-0" />
                                    {order.shopify_order_name || 'View order'}
                                </a>
                            </InfoRow>
                        )}
                        {order.shopify_sync_error && !order.shopify_admin_url && (
                            <InfoRow label="Shopify">
                                <span className="text-amber-700 dark:text-amber-300">{order.shopify_sync_error}</span>
                            </InfoRow>
                        )}
                        {(order.vendor_pos || []).map((po) => (
                            <InfoRow key={po.vendor_id} label="Vendor PO">
                                {po.number}
                                {po.vendor_reference && <div>Order: {po.vendor_reference}</div>}
                                {po.tracking_number && <div>Tracking: {po.tracking_number}</div>}
                            </InfoRow>
                        ))}
                        <InfoRow label="Environment">
                            <span className="capitalize">{order.environment}</span>
                        </InfoRow>
                    </dl>
                </InfoCard>

                {Array.isArray(order.related_tickets) && order.related_tickets.length > 0 && (
                    <InfoCard title="Related tickets">
                        <ul className="space-y-2">
                            {order.related_tickets.map((t) => (
                                <li key={t.id}>
                                    <button
                                        type="button"
                                        onClick={() => onOpenTicket?.(t.id)}
                                        className="inline-flex items-center gap-2 text-sm text-sky-600 hover:underline dark:text-sky-400"
                                    >
                                        <MessageSquare className="h-4 w-4" />
                                        <span className="font-medium">{t.customer_name || t.subject || 'Ticket'}</span>
                                        <span className="text-xs text-slate-500 capitalize dark:text-slate-400">· {t.status}</span>
                                        {t.unread_count > 0 && (
                                            <span className="rounded-full bg-sky-600 px-1.5 py-0.5 text-xs text-white">
                                                {t.unread_count}
                                            </span>
                                        )}
                                    </button>
                                    {t.subject && (
                                        <p className="mt-0.5 pl-6 text-xs text-slate-500 dark:text-slate-400">{t.subject}</p>
                                    )}
                                </li>
                            ))}
                        </ul>
                    </InfoCard>
                )}

                {billingAddr && (
                    <InfoCard title="Billing address">
                        {billingAddr.map((line) => (
                            <p key={line}>{line}</p>
                        ))}
                    </InfoCard>
                )}

            </div>

            <DetailSection title="Line items">
                {lineItems.length > 0 ? (
                    <div className="rounded-lg border border-slate-200 dark:border-slate-700">
                        <table className="w-full table-fixed text-left text-xs @max-[36rem]/details:[&_colgroup]:hidden @max-[36rem]/details:[&_thead]:hidden @max-[36rem]/details:[&_tr]:grid @max-[36rem]/details:[&_td]:flex @max-[36rem]/details:[&_td]:justify-between @max-[36rem]/details:[&_td]:gap-3 @max-[36rem]/details:[&_td]:py-1.5 @max-[36rem]/details:[&_td]:before:font-sans @max-[36rem]/details:[&_td]:before:content-[attr(data-label)]">
                            <colgroup>
                                <col className="w-[42%]" />
                                <col className="w-[22%]" />
                                <col className="w-[8%]" />
                                <col className="w-[14%]" />
                                <col className="w-[14%]" />
                            </colgroup>
                            <thead className="bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400">
                                <tr>
                                    <th className="px-3 py-2.5 font-semibold">Product</th>
                                    <th className="px-3 py-2.5 font-semibold">Marketplace SKU</th>
                                    <th className="px-3 py-2.5 text-right font-semibold">Qty</th>
                                    <th className="px-3 py-2.5 text-right font-semibold">Price</th>
                                    <th className="px-3 py-2.5 text-right font-semibold">Line total</th>
                                </tr>
                            </thead>
                            <tbody>
                                {lineItems.map((it, i) => {
                                    const qty = Number(it.quantity ?? it.qty) || 1;
                                    const unit = it.priceCents;
                                    const lineTotal = unit != null ? unit * qty : null;
                                    const marketplaceSku = (
                                        it.marketplaceSku
                                        || it.sku
                                        || it.externalVariantKey
                                        || it.variantKey
                                        || ''
                                    ).trim();
                                    return (
                                        <tr key={it.lineItemId || i} className="border-t border-slate-100 dark:border-slate-800">
                                            <td data-label="Product" className="px-3 py-2.5 text-slate-800 dark:text-slate-200 align-top">
                                                {it.title || it.name || '—'}
                                            </td>
                                            <td data-label="Marketplace SKU" className="px-3 py-2.5 font-mono text-slate-600 dark:text-slate-400 align-top break-all">
                                                {marketplaceSku || '—'}
                                            </td>
                                            <td data-label="Qty" className="px-3 py-2.5 text-right tabular-nums whitespace-nowrap align-top">{qty}</td>
                                            <td data-label="Price" className="px-3 py-2.5 text-right tabular-nums whitespace-nowrap align-top">{money(unit, currency)}</td>
                                            <td data-label="Line total" className="px-3 py-2.5 text-right tabular-nums whitespace-nowrap font-medium align-top">{money(lineTotal, currency)}</td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                ) : (
                    <p className="text-slate-500 dark:text-slate-400">No line item details from the marketplace.</p>
                )}
            </DetailSection>

            <div className="grid grid-cols-1 gap-3 @min-[36rem]/details:grid-cols-[minmax(0,1fr)_16rem] @min-[36rem]/details:items-start">
                <InfoCard title="Shipping / tracking">
                    {(marketplaceShip.status || marketplaceShip.trackingNumber || marketplaceShip.carrier) ? (
                        <dl className="mb-3 space-y-1.5">
                            {marketplaceShip.status && (
                                <InfoRow label="Shipping status">
                                    <span className="capitalize">{String(marketplaceShip.status).replace(/_/g, ' ')}</span>
                                </InfoRow>
                            )}
                            {marketplaceShip.method && (
                                <InfoRow label="Method">{marketplaceShip.method}</InfoRow>
                            )}
                            {(marketplaceShip.carrier || marketplaceShip.trackingNumber) && (
                                <InfoRow label="Tracking">
                                    {[marketplaceShip.carrier, marketplaceShip.trackingNumber].filter(Boolean).join(' · ')}
                                    {marketplaceShip.trackingUrl && (
                                        <>
                                            {' · '}
                                            <a href={marketplaceShip.trackingUrl} target="_blank" rel="noreferrer" className="text-accent-600 hover:underline">
                                                Track
                                            </a>
                                        </>
                                    )}
                                </InfoRow>
                            )}
                            {marketplaceShip.dispatchedAt && (
                                <InfoRow label="Dispatched">{formatDate(marketplaceShip.dispatchedAt, dateTimeZone)}</InfoRow>
                            )}
                        </dl>
                    ) : null}

                    {order.tracking && (
                        <TrackingDetails
                            tracking={order.tracking}
                            formatDate={(v) => formatDate(v, dateTimeZone)}
                            onReplace={onReplaceTracking ? (t) => onReplaceTracking(order, t) : null}
                            onUpload={onUploadTracking ? (t) => onUploadTracking(order, t) : null}
                            uploadingId={uploadingTrackingId}
                            onMarkUploaded={onMarkUploaded ? (t, v) => onMarkUploaded(order, t, v) : null}
                            markingId={markingUploadedId}
                            markButton={markButton}
                            canEnter={order.purchase_check?.purchase_status === 'purchased'}
                        />
                    )}
                    <p className="mb-1.5 text-xs font-medium text-slate-500 dark:text-slate-400">Submitted to the marketplace from this app</p>
                    {order.shipments?.length ? (
                        <ul className="space-y-1.5 text-slate-600 dark:text-slate-400">
                            {order.shipments.map((sh) => (
                                <li key={sh.id} className="rounded-md bg-slate-50 dark:bg-slate-800/60 px-2.5 py-1.5">
                                    {sh.carrier || '—'} · {sh.tracking_number || 'no tracking'} · {sh.status}
                                    {sh.tracking_url && (
                                        <>
                                            {' · '}
                                            <a href={sh.tracking_url} target="_blank" rel="noreferrer" className="text-accent-600 hover:underline">
                                                Track
                                            </a>
                                        </>
                                    )}
                                    {sh.created_at && ` · ${formatDate(sh.created_at, dateTimeZone)}`}
                                </li>
                            ))}
                        </ul>
                    ) : (
                        <p className="text-slate-500 dark:text-slate-400">No shipments submitted yet. Use the truck icon to add tracking.</p>
                    )}
                </InfoCard>

                <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900/60 p-3.5">
                    <p className="mb-2.5 text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400 text-right">
                        Totals
                    </p>
                    <dl className="space-y-1.5 text-sm">
                        {totals.subtotalCents != null && (
                            <div className="flex justify-between gap-6">
                                <dt className="text-slate-500 dark:text-slate-400">Subtotal</dt>
                                <dd className="tabular-nums text-slate-900 dark:text-slate-100">{money(totals.subtotalCents, currency)}</dd>
                            </div>
                        )}
                        {totals.shippingCents != null && (
                            <div className="flex justify-between gap-6">
                                <dt className="text-slate-500 dark:text-slate-400">Shipping</dt>
                                <dd className="tabular-nums text-slate-900 dark:text-slate-100">{money(totals.shippingCents, currency)}</dd>
                            </div>
                        )}
                        {totals.taxCents != null && (
                            <div className="flex justify-between gap-6">
                                <dt className="text-slate-500 dark:text-slate-400">Tax / GST</dt>
                                <dd className="tabular-nums text-slate-900 dark:text-slate-100">{money(totals.taxCents, currency)}</dd>
                            </div>
                        )}
                        {totals.discountCents != null && Number(totals.discountCents) !== 0 && (
                            <div className="flex justify-between gap-6">
                                <dt className="text-slate-500 dark:text-slate-400">Discount</dt>
                                <dd className="tabular-nums text-slate-900 dark:text-slate-100">-{money(Math.abs(totals.discountCents), currency)}</dd>
                            </div>
                        )}
                        <div className="flex justify-between gap-6 border-t border-slate-200 dark:border-slate-700 pt-2 mt-1 font-semibold text-slate-900 dark:text-slate-100">
                            <dt>Total</dt>
                            <dd className="tabular-nums">{money(totals.totalCents ?? order.total_amount_cents, currency)}</dd>
                        </div>
                        {Number(order.refunded_amount_cents) > 0 && (
                            <div className="flex justify-between gap-6 text-amber-700 dark:text-amber-300">
                                <dt>Refunded</dt>
                                <dd className="tabular-nums">{money(order.refunded_amount_cents, currency)}</dd>
                            </div>
                        )}
                    </dl>
                    {Array.isArray(order.partial_refunds_json) && order.partial_refunds_json.length > 0 && (
                        <ul className="mt-3 space-y-1 text-xs text-slate-500 dark:text-slate-400">
                            {order.partial_refunds_json.map((entry, index) => (
                                <li key={`${entry.at || index}`}>
                                    {entry.percent}% · {money(entry.refund_amount_cents, currency)}
                                    {entry.reason ? ` · ${entry.reason}` : ''}
                                </li>
                            ))}
                        </ul>
                    )}
                </div>
            </div>
        </div>
    );
}

export default function Orders() {
    const navigate = useNavigate();
    const [searchParams, setSearchParams] = useSearchParams();
    const initialStore = searchParams.get('store') || '';
    const initialOrderKey = searchParams.get('order') || '';
    const initialStatus = searchParams.get('status') || 'all';

    const [stores, setStores] = useState([]);
    const [storesLoading, setStoresLoading] = useState(true);
    const [selectedStore, setSelectedStore] = useState(initialStore);
    // The store on screen right now. A response for any other store (a slow load, a 5s refresh or
    // an action started before the user switched stores) is dropped, so one store's orders never
    // show under another.
    const storeRef = useRef(selectedStore);
    storeRef.current = selectedStore;
    const listStoreRef = useRef('');
    const [updating, setUpdating] = useState(false);
    const [page, setPage] = useState(1);
    // Table (cards with actions) or Sheet (spreadsheet you type and paste into); remembered.
    const [view, setView] = useState(() => {
        try { return localStorage.getItem(VIEW_KEY) === 'sheet' ? 'sheet' : 'table'; } catch { return 'table'; }
    });
    // Sheet column filters ({ column: [values to keep] }). Rows you edit stay in view until the filter changes.
    const [colFilters, setColFilters] = useState({});
    const [keepIds, setKeepIds] = useState(() => new Set());
    const changeColFilters = (next) => { setColFilters(next); setKeepIds(new Set()); };
    const chooseView = (v) => {
        setView(v);
        try { localStorage.setItem(VIEW_KEY, v); } catch { /* private mode */ }
    };
    const [pageSize, setPageSize] = useState(() => {
        try {
            const saved = Number(window.localStorage.getItem(PAGE_SIZE_KEY));
            return PAGE_SIZES.includes(saved) ? saved : 50;
        } catch {
            return 50;
        }
    });
    const choosePageSize = (n) => {
        setPageSize(n);
        setPage(1);
        try { window.localStorage.setItem(PAGE_SIZE_KEY, String(n)); } catch { /* not saved: fine */ }
    };
    const isCurrentStore = (storeId) => storeRef.current === storeId;
    const [orders, setOrders] = useState([]);
    const [loading, setLoading] = useState(false);
    const [refreshing, setRefreshing] = useState(false);
    const [creatingTest, setCreatingTest] = useState(false);
    const [message, setMessage] = useState(null);
    const [expandedId, setExpandedId] = useState(null);
    const [shippingOrder, setShippingOrder] = useState(null);
    const [shippingLoading, setShippingLoading] = useState(false);
    const [completingId, setCompletingId] = useState(null);
    const [cancelOrderRow, setCancelOrderRow] = useState(null);
    const [cancelLoading, setCancelLoading] = useState(false);
    const [refundOrderRow, setRefundOrderRow] = useState(null);
    const [refundLoading, setRefundLoading] = useState(false);
    const [exportOpen, setExportOpen] = useState(false);
    const [statusFilter, setStatusFilter] = useState(() => {
        if (initialStatus === 'open' || initialStatus === 'all') return initialStatus === 'open' ? 'open' : 'all';
        if (Object.prototype.hasOwnProperty.call(STATUS_LABELS, initialStatus)) return initialStatus;
        if (PAGE_FILTERS[initialStatus]) return initialStatus;
        return 'all';
    });
    const [customerSearch, setCustomerSearch] = useState('');
    // Vendor filter (auto-buy stores): 'all', a vendor code (amazon_au), or other / unmapped / unchecked / mixed.
    const [vendorFilter, setVendorFilter] = useState('all');

    useEffect(() => {
        getCatalogStores()
            .then((res) => {
                // Managed (full_store) stores plus auto-purchase stores (Auto buying vendor chosen).
                const managed = (Array.isArray(res.data) ? res.data : []).filter(
                    (s) => s.management_mode === 'full_store' || !!s.auto_buy_vendor
                );
                setStores(managed);
                if (initialStore && managed.some((s) => s.id === initialStore)) {
                    setSelectedStore(initialStore);
                } else if (!initialStore && managed.length === 1) {
                    setSelectedStore(managed[0].id);
                }
            })
            .catch(() => setMessage({ text: 'Failed to load stores.', variant: 'error' }))
            .finally(() => setStoresLoading(false));
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const loadOrders = useCallback(
        (refresh = false) => {
            if (!selectedStore) return;
            const store = selectedStore;
            const quiet = !refresh && ordersCache.has(store);
            const setter = refresh ? setRefreshing : quiet ? setUpdating : setLoading;
            setter(true);
            getOrders(store, { refresh })
                .then((res) => {
                    if (storeRef.current !== store) return;
                    const list = Array.isArray(res.data?.orders) ? res.data.orders : [];
                    setOrders(list);
                    const r = res.data?.refresh;
                    if (refresh && r) {
                        const checking = r.checking ? ` Checking stock and profit for ${r.checking} new order(s).` : '';
                        setMessage({ text: (r.message || 'Orders refreshed.') + checking, variant: r.ok ? 'success' : 'error' });
                    }
                    if (initialOrderKey) {
                        const match = list.find((o) => {
                            const inv = String(o.invoice_number || '').toLowerCase();
                            const key = String(o.external_order_key || '').toLowerCase();
                            const want = initialOrderKey.toLowerCase();
                            return inv === want || key === want;
                        });
                        if (match) setExpandedId(match.id);
                    }
                })
                .catch((err) => {
                    if (storeRef.current !== store) return;
                    setMessage({
                        text: err.response?.data?.detail || 'Failed to load orders.',
                        variant: 'error',
                    });
                })
                .finally(() => {
                    if (storeRef.current === store) setter(false);
                });
        },
        [selectedStore, initialOrderKey]
    );

    // After Ship / Done / Cancel / Refund: keep the list on screen and swap in the
    // fresh one when it arrives, instead of clearing it behind "Loading orders…".
    const reloadOrdersQuietly = () => {
        const store = selectedStore;
        if (!store) return;
        getOrders(store)
            .then((res) => {
                if (isCurrentStore(store) && Array.isArray(res.data?.orders)) setOrders(res.data.orders);
            })
            .catch(() => {});
    };

    useEffect(() => {
        setOrders((selectedStore && ordersCache.get(selectedStore)) || []);
        listStoreRef.current = selectedStore;
        setPage(1);
        setColFilters({});
        setKeepIds(new Set());
        setMessage(null);
        setExpandedId(null);
        setSelectedIds([]);
        // A load still running for the previous store no longer clears these itself.
        setRefreshing(false);
        setLoading(false);
        setUpdating(false);
        if (selectedStore) {
            setSearchParams((prev) => {
                const next = new URLSearchParams(prev);
                next.set('store', selectedStore);
                return next;
            }, { replace: true });
            loadOrders(false);
        }
    }, [selectedStore, loadOrders, setSearchParams]);
    // Keep the store's latest list for the next visit (only after it belongs to the selected store).
    useEffect(() => {
        if (listStoreRef.current && orders.length) ordersCache.set(listStoreRef.current, orders);
    }, [orders]);

    // Auto Purchasing: while any order is still being checked, refresh quietly every 5s.
    const anyChecking = orders.some((o) => o.purchase_check?.status === 'checking'
        || ['queued', 'purchasing'].includes(o.purchase_check?.purchase_status)
        || o.purchase_check?.order_id_lookup_pending
        || (o.tracking?.current || []).some((t) => t.upload_pending));
    useEffect(() => {
        if (!anyChecking || !selectedStore) return undefined;
        const storeAtStart = selectedStore;
        const timer = setInterval(() => {
            getOrders(storeAtStart)
                .then((res) => {
                    if (!isCurrentStore(storeAtStart)) return;
                    if (Array.isArray(res.data?.orders)) setOrders(res.data.orders);
                })
                .catch(() => {});
        }, 5000);
        return () => clearInterval(timer);
    }, [anyChecking, selectedStore]);

    const [recheckingId, setRecheckingId] = useState(null);
    const handleRecheck = (order = null) => {
        if (!selectedStore) return;
        const store = selectedStore;
        setRecheckingId(order ? order.id : 'all');
        recheckOrderPurchase(store, order ? order.id : null)
            .then((res) => {
                if (!order) setMessage({ text: res.data?.message || 'Checking orders.', variant: 'success' });
                return getOrders(store);
            })
            .then((res) => {
                if (isCurrentStore(store) && Array.isArray(res?.data?.orders)) setOrders(res.data.orders);
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not start the check.', variant: 'error' });
            })
            .finally(() => setRecheckingId(null));
    };

    // Upload orders (when the Fetch bot is not working, or to keep old orders on this page):
    // 'today' = the whole marketplace file, only today's orders are added and checked;
    // 'history' = complete orders kept for the record (never checked, bought or tracked).
    const [uploadMenu, setUploadMenu] = useState(false);
    const [uploadingFile, setUploadingFile] = useState(false);
    const uploadModeRef = useRef('today');
    const uploadInputRef = useRef(null);
    // A file dropped on the Upload button waits here until the user picks today / history.
    const [droppedUpload, setDroppedUpload] = useState(null);
    const { over: uploadDragOver, props: uploadDropProps } = useFileDrag({
        disabled: uploadingFile,
        onFiles: (files) => {
            const file = files[0];
            if (!file) return;
            if (!fileMatchesAccept(file, '.xlsx,.csv')) {
                setMessage({ text: `${file.name} is not an orders file (.xlsx or .csv).`, variant: 'error' });
                return;
            }
            setDroppedUpload(file);
            setUploadMenu(true);
        },
    });
    const pickUploadFile = (mode) => {
        setUploadMenu(false);
        uploadModeRef.current = mode;
        if (!uploadInputRef.current) return;
        uploadInputRef.current.value = '';
        if (droppedUpload) {
            const file = droppedUpload;
            setDroppedUpload(null);
            feedFilesToInput(uploadInputRef.current, [file]);
            return;
        }
        uploadInputRef.current.click();
    };
    const handleDownloadTemplate = () => {
        setUploadMenu(false);
        setDroppedUpload(null);
        downloadOrdersTemplate(selectedStore)
            .catch((err) => setMessage({ text: err.message || 'Could not download the template.', variant: 'error' }));
    };
    const handleUploadFile = (e) => {
        const file = e.target.files?.[0];
        if (!file || !selectedStore) return;
        const store = selectedStore;
        const mode = uploadModeRef.current;
        setUploadingFile(true);
        importOrdersFile(store, file, { today: mode === 'today', history: mode === 'history' })
            .then((res) => {
                setMessage({ text: res.data?.message || 'Orders file uploaded.', variant: 'success' });
                return getOrders(store);
            })
            .then((res) => {
                if (isCurrentStore(store) && Array.isArray(res?.data?.orders)) setOrders(res.data.orders);
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not upload the orders file.', variant: 'error' });
            })
            .finally(() => setUploadingFile(false));
    };

    // Auto Purchasing: Process (buy one order) after the user confirms.
    const [processOrderRow, setProcessOrderRow] = useState(null);
    const [processForce, setProcessForce] = useState(false);
    const [processingId, setProcessingId] = useState(null);
    const askProcess = (order) => { setProcessForce(false); setProcessOrderRow(order); };
    const askForce = (order) => { setProcessForce(true); setProcessOrderRow(order); };
    const confirmProcess = () => {
        const order = processOrderRow;
        if (!order || !selectedStore) return;
        const store = selectedStore;
        setProcessingId(order.id);
        processOrderPurchase(store, order.id, { force: processForce })
            .then((res) => {
                setMessage({ text: res.data?.message || 'Order sent to the laptop to buy.', variant: 'success' });
                return getOrders(store);
            })
            .then((res) => {
                if (isCurrentStore(store) && Array.isArray(res?.data?.orders)) setOrders(res.data.orders);
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not send the order to buy.', variant: 'error' });
            })
            .finally(() => {
                setProcessingId(null);
                setProcessOrderRow(null);
            });
    };

    // Stop: cancel the laptop run buying this order (the laptop kills the bot).
    const [stopOrderRow, setStopOrderRow] = useState(null);
    const [stoppingId, setStoppingId] = useState(null);
    const confirmStop = () => {
        const order = stopOrderRow;
        if (!order || !selectedStore) return;
        const store = selectedStore;
        setStoppingId(order.id);
        stopOrderPurchase(store, order.id)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Stopping.', variant: 'success' });
                return getOrders(store);
            })
            .then((res) => {
                if (isCurrentStore(store) && Array.isArray(res?.data?.orders)) setOrders(res.data.orders);
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not stop this order.', variant: 'error' });
            })
            .finally(() => {
                setStoppingId(null);
                setStopOrderRow(null);
            });
    };

    // Vendor order number typed by the user (the bot could not read it: UNREAD).
    const [savingVendorNumberId, setSavingVendorNumberId] = useState(null);
    // Orders Sheet: save typed / pasted cells, then show the server's copy of the changed orders.
    const saveSheet = useCallback((changes) => saveOrdersSheet(selectedStore, changes).then((res) => {
        setKeepIds((prev) => new Set([...prev, ...changes.map((c) => c.order_id)]));
        const rows = res.data?.orders || [];
        if (rows.length) {
            const byId = new Map(rows.map((r) => [r.id, r]));
            setOrders((prev) => prev.map((o) => (byId.has(o.id) ? { ...o, ...byId.get(o.id) } : o)));
        }
        return res.data;
    }), [selectedStore]);

    const saveVendorNumber = (order, number) => {
        if (!selectedStore) return false;
        setSavingVendorNumberId(order.id);
        return setVendorOrderNumber(selectedStore, order.id, number)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Vendor order number saved.', variant: 'success' });
                const pc = res.data?.purchase_check;
                if (pc) setOrders((prev) => prev.map((o) => (o.id === order.id ? { ...o, purchase_check: pc } : o)));
                return true;
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not save the vendor order number.', variant: 'error' });
                return false;
            })
            .finally(() => setSavingVendorNumberId(null));
    };

    // Mark as purchased: the user bought the order by hand (order bot not working) and types the number.
    const [markingPurchasedId, setMarkingPurchasedId] = useState(null);
    const markPurchased = (order, number) => {
        if (!selectedStore) return false;
        setMarkingPurchasedId(order.id);
        return markOrderPurchased(selectedStore, order.id, number)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Order marked as purchased.', variant: 'success' });
                const pc = res.data?.purchase_check;
                if (pc) setOrders((prev) => prev.map((o) => (o.id === order.id ? { ...o, purchase_check: pc } : o)));
                return true;
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not mark the order as purchased.', variant: 'error' });
                return false;
            })
            .finally(() => setMarkingPurchasedId(null));
    };

    // "Uploaded on marketplace" tickbox on a tracking number.
    const [markingUploadedId, setMarkingUploadedId] = useState(null);
    const handleMarkUploaded = (order, row, uploaded) => {
        if (!selectedStore) return;
        setMarkingUploadedId(row.id);
        markTrackingUploaded(selectedStore, order.id, row.id, uploaded)
            .then((res) => {
                const tr = res.data?.tracking;
                if (tr) setOrders((prev) => prev.map((o) => (o.id === order.id ? { ...o, tracking: tr } : o)));
                // US: the order can leave the list that is shown, so say where it went.
                if (selectedStoreData?.timezone === US_TZ) {
                    setMessage({
                        text: uploaded ? `Order ${order.invoice_number}: ${row.tracking_number} is marked as uploaded. The order is Completed.`
                            : `Order ${order.invoice_number}: the mark is taken away.`,
                        variant: 'success',
                    });
                }
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not save it.', variant: 'error' });
            })
            .finally(() => setMarkingUploadedId(null));
    };

    // Recheck order ID: the laptop finds the vendor order number of a processed order that has none.
    const [recheckingOrderIdId, setRecheckingOrderIdId] = useState(null);
    const handleRecheckOrderId = (order) => {
        if (!selectedStore) return;
        setRecheckingOrderIdId(order.id);
        recheckOrderId(selectedStore, order.id)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Looking up the vendor order number.', variant: 'success' });
                const pc = res.data?.purchase_check;
                if (pc) setOrders((prev) => prev.map((o) => (o.id === order.id ? { ...o, purchase_check: pc } : o)));
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not start Recheck order ID.', variant: 'error' });
            })
            .finally(() => setRecheckingOrderIdId(null));
    };

    // Upload tracking (top button): the window that checks what is ready, then one upload job.
    const [uploadAllOpen, setUploadAllOpen] = useState(false);
    // Tracking Bot: Get tracking (one order or the whole store) and Replace / Add a tracking number.
    const [gettingTrackingId, setGettingTrackingId] = useState(null);
    const [trackingEdit, setTrackingEdit] = useState(null); // { order, tracking } (tracking null = add)
    const [savingTracking, setSavingTracking] = useState(false);
    const setOrderTracking = (orderId, tracking) => {
        if (tracking) setOrders((prev) => prev.map((o) => (o.id === orderId ? { ...o, tracking } : o)));
    };
    const handleGetTracking = (order) => {
        if (!selectedStore) return;
        const store = selectedStore;
        setGettingTrackingId(order ? order.id : 'all');
        const shownIds = !order && vendorFiltered ? filteredOrders.filter((o) => o.tracking?.can_get).map((o) => o.id) : null;
        if (shownIds && !shownIds.length) {
            setGettingTrackingId(null);
            setMessage({ text: `None of the orders shown can get tracking (orders bought from ${hasBuyingLaptop ? 'Amazon or eBay' : 'Amazon AU, Costway AU or eBay AU'} with an order number).`, variant: 'warning' });
            return;
        }
        (order ? getOrderTracking(store, order.id) : getStoreTracking(store, shownIds))
            .then((res) => {
                setMessage({ text: res.data?.message || 'Getting tracking on the laptop.', variant: 'success' });
                if (order) {
                    setOrderTracking(order.id, res.data?.tracking);
                    return null;
                }
                if (!res.data?.queued) return null;
                getOrdersFetch(store).then((r) => {
                    if (!isCurrentStore(store)) return;
                    takeBotStatus(r.data);
                    trackingRunRef.current = r.data?.tracking_run || null;
                }).catch(() => {});
                return getOrders(store).then((r) => {
                    if (isCurrentStore(store) && Array.isArray(r?.data?.orders)) setOrders(r.data.orders);
                });
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not start Get tracking.', variant: 'error' });
            })
            .finally(() => setGettingTrackingId(null));
    };
    const [uploadingTrackingId, setUploadingTrackingId] = useState(null);
    const handleUploadTracking = (order, row) => {
        if (!selectedStore || !row) return;
        setUploadingTrackingId(row.id);
        uploadOrderTracking(selectedStore, order.id, row.id)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Uploading the tracking on the laptop.', variant: 'success' });
                setOrderTracking(order.id, res.data?.tracking);
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not start the upload.', variant: 'error' });
            })
            .finally(() => setUploadingTrackingId(null));
    };
    const submitTracking = (data) => {
        const edit = trackingEdit;
        if (!edit || !selectedStore) return;
        setSavingTracking(true);
        saveOrderTracking(selectedStore, edit.order.id, data)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Tracking saved.', variant: 'success' });
                setOrderTracking(edit.order.id, res.data?.tracking);
                setTrackingEdit(null);
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not save the tracking number.', variant: 'error' });
            })
            .finally(() => setSavingTracking(false));
    };

    // Add item ID: the Amazon or eBay item of an order's SKUs that are not mapped.
    const [itemIdOrderId, setItemIdOrderId] = useState(null);
    const [savingItemIds, setSavingItemIds] = useState(false);
    const [itemIdError, setItemIdError] = useState('');
    const openItemIds = (order) => {
        setItemIdError('');
        setItemIdOrderId(order.id);
    };
    const submitItemIds = (items) => {
        const store = selectedStore;
        setSavingItemIds(true);
        setItemIdError('');
        saveOrderItemLinks(store, itemIdOrderId, items)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Saved. Checking the order again.', variant: 'success' });
                setItemIdOrderId(null);
                // Other orders with the same SKU are checked again too.
                return getOrders(store).then((list) => {
                    if (isCurrentStore(store) && Array.isArray(list?.data?.orders)) setOrders(list.data.orders);
                }).catch(() => {});
            })
            .catch((err) => setItemIdError(err.response?.data?.detail || 'Could not save the item ID.'))
            .finally(() => setSavingItemIds(false));
    };

    // Selected orders (checkboxes): Process, Recheck or Get tracking on just those.
    const [selectedIds, setSelectedIds] = useState([]);
    const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
    const toggleSelected = (id) => setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
    const [bulkBusy, setBulkBusy] = useState('');
    const runBulk = (kind, call, okText, errText) => {
        if (!selectedStore || !selectedIds.length) return;
        const store = selectedStore;
        setBulkBusy(kind);
        call(store, selectedIds)
            .then((res) => {
                setMessage({ text: res.data?.message || okText, variant: 'success' });
                return getOrders(store);
            })
            .then((res) => {
                if (isCurrentStore(store) && Array.isArray(res?.data?.orders)) setOrders(res.data.orders);
            })
            .catch((err) => setMessage({ text: err.response?.data?.detail || errText, variant: 'error' }))
            .finally(() => setBulkBusy(''));
    };
    const recheckSelected = () => runBulk('recheck', (store, ids) => recheckOrderPurchase(store, null, ids),
        'Checking the selected orders.', 'Could not start the check.');
    const trackSelected = () => runBulk('tracking', (store, ids) => getStoreTracking(store, ids),
        'Getting tracking for the selected orders.', 'Could not start Get tracking.');

    // Process all: every order that is ready to buy (in profit, no errors, not bought yet).
    const inProfit = orders.filter((o) => !o.is_history && o.purchase_check?.status === 'buyable'
        && !purchaseLocked(o.purchase_check));
    // Stopped or cut off while buying: only the order's own Process button buys it again.
    const readyToBuy = inProfit.filter((o) => !o.purchase_check.may_be_paid);
    const maybePaid = inProfit.length - readyToBuy.length;
    const [processAllMenu, setProcessAllMenu] = useState(false);
    const [processAllVendor, setProcessAllVendor] = useState('');
    const [processAllOpen, setProcessAllOpen] = useState(false);
    const [processingAll, setProcessingAll] = useState(false);
    // Process selected: the same confirm box, limited to the ticked orders that are ready to buy.
    const [processSelected, setProcessSelected] = useState(false);
    const askProcessAll = (vendor) => {
        setProcessAllMenu(false);
        setProcessAllVendor(vendor);
        setProcessSelected(false);
        setProcessAllOpen(true);
    };
    const askProcessSelected = () => {
        setProcessAllVendor('');
        setProcessSelected(true);
        setProcessAllOpen(true);
    };
    const confirmProcessAll = () => {
        if (!selectedStore) return;
        const store = selectedStore;
        setProcessingAll(true);
        processAllOrders(store, processAllVendor, processSelected ? selectedIds : null)
            .then((res) => {
                if (processSelected) setSelectedIds([]);
                const r = res.data || {};
                setMessage({ text: r.message || 'Orders sent to the laptop to buy.', variant: r.not_sent?.length ? 'warning' : 'success' });
                return getOrders(store);
            })
            .then((res) => {
                if (isCurrentStore(store) && Array.isArray(res?.data?.orders)) setOrders(res.data.orders);
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not send the orders to buy.', variant: 'error' });
            })
            .finally(() => {
                setProcessingAll(false);
                setProcessAllOpen(false);
            });
    };

    const openTicket = (ticketId) => {
        if (!selectedStore || !ticketId) return;
        navigate(`/tickets?store=${encodeURIComponent(selectedStore)}&ticket=${encodeURIComponent(ticketId)}`);
    };

    const handleCreateTestOrder = () => {
        setCreatingTest(true);
        createTestOrder(selectedStore)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Test order created.', variant: 'success' });
                loadOrders(true);
            })
            .catch((err) => {
                setMessage({
                    text: err.response?.data?.detail || err.response?.data?.message || 'Test order failed.',
                    variant: 'error',
                });
            })
            .finally(() => setCreatingTest(false));
    };

    const handleSubmitShipping = (form) => {
        if (!shippingOrder) return;
        setShippingLoading(true);
        submitOrderShipping(selectedStore, shippingOrder.id, form)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Shipping info sent.', variant: 'success' });
                setShippingOrder(null);
                reloadOrdersQuietly();
            })
            .catch((err) => {
                setMessage({
                    text: err.response?.data?.detail || err.response?.data?.message || 'Shipping submit failed.',
                    variant: 'error',
                });
            })
            .finally(() => setShippingLoading(false));
    };

    const handleCancelOrder = ({ reason }) => {
        if (!cancelOrderRow) return;
        setCancelLoading(true);
        cancelOrder(selectedStore, cancelOrderRow.id, { reason })
            .then((res) => {
                const marketplaceOk = res.data?.marketplace_ok !== false;
                setMessage({
                    text: res.data?.message || 'Order cancelled.',
                    variant: marketplaceOk ? 'success' : 'warning',
                });
                setCancelOrderRow(null);
                reloadOrdersQuietly();
            })
            .catch((err) => {
                setMessage({
                    text: err.response?.data?.detail || err.response?.data?.message || 'Cancel failed.',
                    variant: 'error',
                });
            })
            .finally(() => setCancelLoading(false));
    };

    const handlePartialRefund = ({ refundType, percent, reason, note }) => {
        if (!refundOrderRow) return;
        setRefundLoading(true);
        const request = refundType === 'full'
            ? cancelOrder(selectedStore, refundOrderRow.id, {
                reason: note ? `${reason} — ${note}` : reason,
            })
            : partialRefundOrder(selectedStore, refundOrderRow.id, { percent, reason, note });
        request
            .then((res) => {
                const marketplaceOk = res.data?.marketplace_ok !== false;
                setMessage({
                    text: res.data?.message || (refundType === 'full' ? 'Order refunded.' : 'Partial refund sent.'),
                    variant: marketplaceOk ? 'success' : 'warning',
                });
                setRefundOrderRow(null);
                reloadOrdersQuietly();
            })
            .catch((err) => {
                setMessage({
                    text: err.response?.data?.detail || err.response?.data?.message || 'Refund failed.',
                    variant: 'error',
                });
            })
            .finally(() => setRefundLoading(false));
    };

    const handleComplete = (order) => {
        setCompletingId(order.id);
        completeOrderShipping(selectedStore, order.id)
            .then((res) => {
                setMessage({ text: res.data?.message || 'Shipping marked complete.', variant: 'success' });
                reloadOrdersQuietly();
            })
            .catch((err) => {
                setMessage({
                    text: err.response?.data?.detail || err.response?.data?.message || 'Mark complete failed.',
                    variant: 'error',
                });
            })
            .finally(() => setCompletingId(null));
    };

    const selectedStoreData = useMemo(
        () => stores.find((s) => s.id === selectedStore),
        [stores, selectedStore]
    );
    // Tracking column (Tracking Bot) on auto-buy stores. Must come after selectedStoreData is set.
    const showTracking = !!selectedStoreData?.auto_buy_vendor;
    // Reverb and Etsy: Export Excel, the template and Upload order history are the same sheet.
    const hasSalesSheet = ['reverb', 'etsy'].includes((selectedStoreData?.marketplace_code || '').toLowerCase());

    // Process all by vendor. The vendor an order is bought from (same rule as the server):
    // its lines' vendor, else the store's.
    const orderVendor = (o) => {
        const vs = [...new Set((o.purchase_check?.lines || []).map((l) => l.auto_buy_vendor).filter(Boolean))];
        if (vs.length === 1) return vs[0];
        return vs.length ? '' : (selectedStoreData?.auto_buy_vendor || '');
    };
    // Vendor filter: the vendor an order is bought from, or why it has none.
    const vendorKey = (o) => {
        const lines = o.purchase_check?.lines || [];
        const vs = [...new Set(lines.map((l) => l.auto_buy_vendor).filter(Boolean))];
        if (vs.length > 1) return 'mixed';
        if (vs.length === 1) return vs[0];
        if (!o.purchase_check) return 'unchecked';
        if (lines.some((l) => l.status === 'other_vendor')) return 'other';
        if (!lines.length || lines.some((l) => l.status === 'not_mapped')) return 'unmapped';
        return selectedStoreData?.auto_buy_vendor || 'unmapped';
    };
    const showVendorFilter = !!selectedStoreData?.auto_buy_vendor;
    const VENDOR_SPECIAL = { other: 'Other vendor', unmapped: 'Not mapped', unchecked: 'Not checked yet', mixed: 'Two vendors' };
    const vendorFilterOptions = useMemo(() => {
        if (!showVendorFilter) return [];
        const counts = {};
        orders.forEach((o) => { const k = vendorKey(o); counts[k] = (counts[k] || 0) + 1; });
        const storeCodes = (selectedStoreData?.auto_buy_vendors || []).map((r) => r?.vendor || r).filter((v) => typeof v === 'string' && v);
        const codes = [...new Set([...storeCodes, ...Object.keys(counts).filter((k) => !VENDOR_SPECIAL[k])])];
        const opts = [{ value: 'all', label: `All vendors (${orders.length})` }];
        codes.forEach((c) => opts.push({ value: c, label: `${autoBuyVendorLabel(c) || c} (${counts[c] || 0})` }));
        Object.keys(VENDOR_SPECIAL).forEach((k) => {
            if (counts[k] || vendorFilter === k) opts.push({ value: k, label: `${VENDOR_SPECIAL[k]} (${counts[k] || 0})` });
        });
        return opts;
    }, [orders, selectedStoreData, vendorFilter]); // eslint-disable-line react-hooks/exhaustive-deps
    const vendorStoreKey = selectedStore ? `ordersVendorFilter:${selectedStore}` : '';
    useEffect(() => {
        if (!showVendorFilter || !vendorStoreKey) {
            setVendorFilter('all');
            return;
        }
        let saved = '';
        try { saved = window.localStorage.getItem(vendorStoreKey) || ''; } catch { saved = ''; }
        const codes = (selectedStoreData?.auto_buy_vendors || []).map((r) => r?.vendor || r);
        const fallback = codes.includes('amazon_au') || selectedStoreData?.auto_buy_vendor === 'amazon_au' ? 'amazon_au' : 'all';
        setVendorFilter(saved || fallback);
    }, [vendorStoreKey, showVendorFilter]); // eslint-disable-line react-hooks/exhaustive-deps
    const chooseVendorFilter = (v) => {
        setVendorFilter(v);
        try { if (vendorStoreKey) window.localStorage.setItem(vendorStoreKey, v); } catch { /* not saved: fine */ }
    };
    const vendorFiltered = showVendorFilter && vendorFilter !== 'all';
    // Process all follows the vendor filter: only the ready orders of the vendor shown.
    const readyShown = vendorFiltered ? readyToBuy.filter((o) => vendorKey(o) === vendorFilter) : readyToBuy;
    // Orders whose last purchase failed but are still in profit: Process all tries them again.
    const retryShown = readyShown.filter((o) => o.purchase_check?.purchase_status === 'failed').length;
    const readySummary = `${readyShown.length - retryShown} ready to buy + ${retryShown} eligible to retry after a failed purchase. No selection needed.`
        + (maybePaid ? ` ${maybePaid} left out because ${maybePaid === 1 ? 'it' : 'they'} may be paid already: check the vendor account.` : '');
    const readyByVendor = readyToBuy.reduce((acc, o) => {
        const v = orderVendor(o);
        if (v) acc[v] = (acc[v] || 0) + 1;
        return acc;
    }, {});
    const storeVendors = (selectedStoreData?.auto_buy_vendors || []).map((r) => r?.vendor || r).filter((v) => typeof v === 'string' && v);
    const vendorChoices = [...new Set([...storeVendors, ...Object.keys(readyByVendor)])];
    const processAllList = processSelected
        ? readyToBuy.filter((o) => selectedSet.has(o.id))
        : processAllVendor ? readyToBuy.filter((o) => orderVendor(o) === processAllVendor) : readyToBuy;
    // Add item ID for what is not mapped, else Add alternative (US orders that are not bought yet). ``small``: in the table.
    const itemIdButton = (order, { small = false } = {}) => (
        <ItemIdButton small={small} lines={itemIdLines(order, storeVendors)} onClick={() => openItemIds(order)} />
    );
    const itemIdOrder = itemIdOrderId ? orders.find((o) => o.id === itemIdOrderId) : null;
    // Checkbox selection (auto-buy stores): select all ticks every order the filter shows.
    const canSelect = !!selectedStoreData?.auto_buy_vendor;
    const selectedOrders = orders.filter((o) => selectedSet.has(o.id));
    const selectedReady = readyToBuy.filter((o) => selectedSet.has(o.id)).length;
    const selectedTrackable = selectedOrders.filter((o) => o.tracking?.can_get).length;
    const readyEarning = processAllList.reduce((sum, o) => sum + (Number(o.purchase_check?.earning_cents) || 0), 0);

    const marketplaceCode = (selectedStoreData?.marketplace_code || '').toLowerCase();
    // Auto-purchase store whose orders do not come from a marketplace API (e.g. Kogan-TFS):
    // its orders are fetched by the worker laptop, so the API fetch button is replaced.
    const isAutoPurchaseOnly = !!selectedStoreData?.auto_buy_vendor
        && selectedStoreData?.management_mode !== 'full_store';
    // The worker laptop downloads the orders file from the Kogan and BigW (MyDeal) portals. A Reverb or Etsy store
    // is fetched by its account's own fetch laptop, once one is set up (Fetch laptops). The other auto-purchase
    // stores get their orders from Upload today's orders, and Fetch there loads the orders saved on the server.
    const [fetchLaptop, setFetchLaptop] = useState(null);
    const [laptopsOpen, setLaptopsOpen] = useState(false);
    const [buyingLaptopOpen, setBuyingLaptopOpen] = useState(false);
    const laptopFetch = isAutoPurchaseOnly
        && (['kogan', 'mydeal', 'bigw'].includes(marketplaceCode) || !!fetchLaptop?.set_up);
    const hasFetchLaptops = isAutoPurchaseOnly && ['reverb', 'etsy'].includes(marketplaceCode);
    const uploadOnly = isAutoPurchaseOnly && !laptopFetch;
    // Any store with an Auto buying vendor (also API-connected ones): bot status line and Tracking Bot.
    const isAutoBuyStore = !!selectedStoreData?.auto_buy_vendor;
    // US stores share one buying laptop with a one-click setup. The AU laptops are set up by hand.
    const hasBuyingLaptop = ['amazon', 'ebay'].includes(selectedStoreData?.auto_buy_vendor);

    // Auto Purchasing: Fetch (laptop downloads the marketplace orders file).
    const [fetchJob, setFetchJob] = useState(null);
    const [, setLaptopOnline] = useState(null);
    const [bots, setBots] = useState(null);
    const [trackingRun, setTrackingRun] = useState(null);
    const [startingFetch, setStartingFetch] = useState(false);
    const fetchActive = ['pending', 'running'].includes(fetchJob?.status);
    const takeBotStatus = (data) => {
        setLaptopOnline(!!data?.laptop_online);
        if (data && 'bots' in data) setBots(data.bots || null);
        if (data && 'tracking_run' in data) setTrackingRun(data.tracking_run || null);
        if (data && 'fetch_laptop' in data) setFetchLaptop(data.fetch_laptop || null);
    };
    useEffect(() => {
        setFetchJob(null);
        setLaptopOnline(null);
        setBots(null);
        setTrackingRun(null);
        setFetchLaptop(null);
        if (!selectedStore || !isAutoBuyStore) return;
        const store = selectedStore;
        getOrdersFetch(store)
            .then((res) => {
                if (!isCurrentStore(store)) return;
                setFetchJob(res.data?.fetch || null);
                takeBotStatus(res.data);
            })
            .catch(() => {});
    }, [selectedStore, isAutoBuyStore]);
    // Every 30 s: which bots are online and the last tracking jobs; when one of them ends, reload the
    // orders so the numbers it read show up.
    const trackingRunRef = useRef(null);
    useEffect(() => {
        trackingRunRef.current = null;
        if (!selectedStore || !isAutoBuyStore) return undefined;
        const store = selectedStore;
        const timer = setInterval(() => {
            getOrdersFetch(store)
                .then((res) => {
                    if (!isCurrentStore(store)) return;
                    takeBotStatus(res.data);
                    const run = res.data?.tracking_run || null;
                    const before = trackingRunRef.current;
                    trackingRunRef.current = run;
                    const ended = before && run && before.id === run.id && run.left < before.left;
                    if (ended) {
                        getOrders(store).then((r) => {
                            if (isCurrentStore(store) && Array.isArray(r.data?.orders)) setOrders(r.data.orders);
                        }).catch(() => {});
                    }
                })
                .catch(() => {});
        }, 30000);
        return () => clearInterval(timer);
    }, [selectedStore, isAutoBuyStore]);
    useEffect(() => {
        if (trackingRunRef.current === null) trackingRunRef.current = trackingRun;
    }, [trackingRun]);
    useEffect(() => {
        if (!fetchActive || !selectedStore) return undefined;
        const storeAtStart = selectedStore;
        const timer = setInterval(() => {
            getOrdersFetch(storeAtStart)
                .then((res) => {
                    if (!isCurrentStore(storeAtStart)) return;
                    const job = res.data?.fetch || null;
                    takeBotStatus(res.data);
                    setFetchJob(job);
                    if (job && !['pending', 'running'].includes(job.status)) {
                        setMessage({
                            text: job.status === 'finished'
                                ? (job.message || 'Orders file fetched.')
                                : `Fetch ${job.status}: ${job.message || job.error || 'see the laptop agent window.'}`,
                            variant: job.status === 'finished' ? 'success' : 'error',
                        });
                        getOrders(storeAtStart).then((r) => {
                            if (isCurrentStore(storeAtStart) && Array.isArray(r.data?.orders)) setOrders(r.data.orders);
                        }).catch(() => {});
                    }
                })
                .catch(() => {});
        }, 5000);
        return () => clearInterval(timer);
    }, [fetchActive, selectedStore]);
    const handleStartFetch = () => {
        if (!selectedStore) return;
        const store = selectedStore;
        setStartingFetch(true);
        startOrdersFetch(store)
            .then((res) => {
                if (!isCurrentStore(store)) return;
                setFetchJob(res.data?.fetch || null);
                takeBotStatus(res.data);
                setMessage({ text: res.data?.message || 'Fetch sent to the worker laptop.', variant: (res.data?.fetch_laptop || { online: res.data?.laptop_online }).online ? 'success' : 'warning' });
            })
            .catch((err) => {
                setMessage({ text: err.response?.data?.detail || 'Could not start the fetch.', variant: 'error' });
            })
            .finally(() => setStartingFetch(false));
    };

    const isReverb = marketplaceCode === 'reverb';
    const isMydeal = marketplaceCode === 'mydeal';
    const isBunnings = marketplaceCode === 'bunnings';
    const canPartialRefund = supportsPartialRefund(marketplaceCode);
    // Etsy's API has no seller cancel/refund (done in Etsy Shop Manager); Shopify
    // orders are cancelled or refunded in Shopify admin.
    const canCancel = marketplaceCode !== 'etsy' && marketplaceCode !== 'shopify';
    const orderIdLabel = isReverb || isBunnings ? 'Order ID' : 'Invoice';
    const isUsStore = selectedStoreData?.timezone === US_TZ;
    // US stores that buy by themselves have only four statuses (usStatus.js).
    const fourStatuses = isUsStore && !!selectedStoreData?.auto_buy_vendor;
    const statusText = fourStatuses ? usSheetStatus : sheetStatus;
    // The store's fetch laptop puts the tracking on Reverb or Etsy, only on a click.
    const uploadsByFetchLaptop = isUsStore && ['reverb', 'etsy'].includes((selectedStoreData?.marketplace_code || '').toLowerCase());
    const orderDateTz = isMydeal ? MYDEAL_TZ : isUsStore ? US_TZ : undefined;

    const baseFilteredOrders = useMemo(() => {
        let list = orders;
        if (statusFilter && statusFilter !== 'all') {
            if (statusFilter === 'open') {
                list = list.filter((o) => o.status === 'new' || o.status === 'paid');
            } else if (PAGE_FILTERS[statusFilter]) {
                list = list.filter(PAGE_FILTERS[statusFilter].match);
            } else {
                list = list.filter((o) => o.status === statusFilter);
            }
        }
        if (vendorFiltered) {
            list = list.filter((o) => vendorKey(o) === vendorFilter);
        }
        const query = customerSearch.trim();
        if (query) {
            list = list.filter((o) => orderMatchesCustomerSearch(o, query));
        }
        // Newest purchase date first; same date ordered by later time first.
        return [...list].sort(compareOrdersNewestFirst);
    }, [orders, statusFilter, customerSearch, vendorFiltered, vendorFilter]); // eslint-disable-line react-hooks/exhaustive-deps
    const colFilterKeys = Object.keys(colFilters);
    const sheetFilterOn = view === 'sheet' && colFilterKeys.length > 0;
    const filteredOrders = useMemo(() => {
        if (!sheetFilterOn) return baseFilteredOrders;
        return baseFilteredOrders.filter((o) => keepIds.has(o.id)
            || colFilterKeys.every((k) => colFilters[k].includes(sheetCellValue(o, k, statusText, isUsStore))));
    }, [baseFilteredOrders, colFilters, keepIds, sheetFilterOn, isUsStore, statusText]); // eslint-disable-line react-hooks/exhaustive-deps
    // Desktop table: optional columns only show when an order on screen uses them.
    const showVendorPo = filteredOrders.some((o) => (o.vendor_pos || []).length > 0);
    const showTicketCol = filteredOrders.some((o) => Array.isArray(o.related_tickets) && o.related_tickets.length > 0);
    // Reserve space for the invoice and customer when vendor and ticket data compete for width.
    const denseTable = showTracking && (showVendorPo || showTicketCol);
    const desktopColCount = 6 + (canSelect ? 1 : 0) + (showVendorPo ? 1 : 0) + (showTracking ? 1 : 0) + (showTicketCol ? 1 : 0);

    // Paging: the table draws one page; filters, counts, Process all and Export still use every order.
    const pageCount = Math.max(1, Math.ceil(filteredOrders.length / pageSize));
    const currentPage = Math.min(page, pageCount);
    const pageStart = (currentPage - 1) * pageSize;
    const pagedOrders = filteredOrders.slice(pageStart, pageStart + pageSize);
    // Select all: every order on this page (the bulk bar offers all matching orders).
    const visibleIds = pagedOrders.map((o) => o.id);
    const allVisibleSelected = visibleIds.length > 0 && visibleIds.every((id) => selectedSet.has(id));
    const someVisibleSelected = !allVisibleSelected && visibleIds.some((id) => selectedSet.has(id));
    const toggleAllVisible = () => setSelectedIds((prev) => (allVisibleSelected
        ? prev.filter((id) => !visibleIds.includes(id))
        : [...new Set([...prev, ...visibleIds])]));

    useEffect(() => {
        setPage(1);
    }, [statusFilter, customerSearch, vendorFilter, pageSize, colFilters]);
    useEffect(() => {
        if (!expandedId) return;
        const i = filteredOrders.findIndex((o) => o.id === expandedId);
        if (i >= 0) setPage(Math.floor(i / pageSize) + 1);
    }, [expandedId]); // eslint-disable-line react-hooks/exhaustive-deps

    const statusFilterOptions = useMemo(() => {
        if (fourStatuses) {
            const past = orders.filter(BOT_FILTERS.history.match).length;
            return [
                { value: 'all', label: 'All statuses' },
                ...US_FILTER_OPTIONS.map(([value, f]) => ({ value, label: `${f.label} (${orders.filter(f.match).length})` })),
                ...(past ? [{ value: 'history', label: `History orders (${past})` }] : []),
            ];
        }
        const present = new Set(orders.map((o) => o.status).filter(Boolean));
        const opts = [
            { value: 'all', label: 'All statuses' },
            { value: 'open', label: 'Open (new + paid)' },
        ];
        Object.keys(STATUS_LABELS).forEach((key) => {
            if (present.has(key) || key === statusFilter) {
                opts.push({ value: key, label: STATUS_LABELS[key] });
            }
        });
        // Include any unexpected statuses present in data
        present.forEach((key) => {
            if (!STATUS_LABELS[key]) {
                opts.push({ value: key, label: key });
            }
        });
        // Auto-buy stores: buying, tracking, marketplace upload and history, with how many orders each matches.
        if (selectedStoreData?.auto_buy_vendor) {
            opts.forEach((opt) => { opt.group = 'Marketplace status'; });
            Object.entries(BOT_FILTERS).forEach(([value, f]) => {
                const n = orders.filter(f.match).length;
                opts.push({ value, label: `${f.label} (${n})`, group: f.group });
            });
        }
        return opts;
    }, [orders, statusFilter, selectedStoreData?.auto_buy_vendor, fourStatuses]);

    // Quick status tabs above the table (the Status dropdown keeps every filter).
    // Counts follow the vendor filter and the search box, so a tab's number matches the rows it shows.
    const statusTabs = useMemo(() => {
        const query = customerSearch.trim();
        const base = orders.filter((o) => (!vendorFiltered || vendorKey(o) === vendorFilter)
            && (!query || orderMatchesCustomerSearch(o, query)));
        const count = (fn) => base.filter(fn).length;
        if (fourStatuses) {
            return [
                { value: 'all', label: 'All', count: base.length },
                ...US_FILTER_OPTIONS.map(([value, f]) => ({ value, label: f.label, count: count(f.match) })),
            ];
        }
        if (selectedStoreData?.auto_buy_vendor) {
            const tabs = [{ value: 'all', label: 'All', count: base.length }];
            [
                ['buy:buyable', 'Ready to buy', true],
                ['buy:purchased', 'Purchased', true],
                ['up:not', 'Tracking not uploaded', false],
                ['buy:blocked', 'Needs attention', false],
                ['buy:failed', 'Purchase failed', false],
            ].forEach(([value, label, always]) => {
                const n = count(BOT_FILTERS[value].match);
                if (always || n > 0 || statusFilter === value) tabs.push({ value, label, count: n });
            });
            return tabs;
        }
        const tabs = [
            { value: 'all', label: 'All', count: base.length },
            { value: 'open', label: 'Open', count: count((o) => o.status === 'new' || o.status === 'paid') },
        ];
        Object.keys(STATUS_LABELS).forEach((key) => {
            const n = count((o) => o.status === key);
            if (n > 0 || statusFilter === key) tabs.push({ value: key, label: STATUS_LABELS[key], count: n });
        });
        return tabs;
    }, [orders, statusFilter, selectedStoreData?.auto_buy_vendor, fourStatuses, vendorFiltered, vendorFilter, customerSearch]); // eslint-disable-line react-hooks/exhaustive-deps

    return (
        <div className={`@container/orders w-full min-w-0 space-y-4 wrap-anywhere ${canSelect && selectedIds.length ? 'pb-52 sm:pb-28 xl:pb-20' : ''}`}>
            <PageHeader
                title="Orders"
                description="Managed marketplace orders. Expand a row for customer, address and shipping details."
                actions={(
                    <div className="w-full sm:w-80 @min-[75rem]/orders:w-96">
                        <Select
                            label="Managed store"
                            value={selectedStore}
                            onChange={(e) => {
                                setSelectedStore(e.target.value);
                                setStatusFilter('all');
                                setCustomerSearch('');
                            }}
                            options={[
                                { value: '', label: storesLoading ? 'Loading stores…' : 'Select a store' },
                                ...stores.map((s) => ({
                                    value: s.id,
                                    label: `${s.name}${s.marketplace_name ? ` (${s.marketplace_name})` : ''}${
                                        s.auto_buy_vendor ? ' · Auto buy' : ''
                                    }`,
                                })),
                            ]}
                        />
                    </div>
                )}
            />

            {message && (
                <div
                    className={`rounded-lg border px-4 py-3 text-sm ${
                        message.variant === 'error'
                            ? 'border-rose-200 dark:border-rose-800 bg-rose-50 dark:bg-rose-900/20 text-rose-700 dark:text-rose-300'
                            : message.variant === 'warning'
                              ? 'border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 text-amber-800 dark:text-amber-200'
                              : 'border-emerald-200 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-900/20 text-emerald-700 dark:text-emerald-300'
                    }`}
                >
                    {message.text}
                </div>
            )}

            {selectedStore && isAutoBuyStore && (fetchJob || bots || trackingRun) && (
                <BotStatusLine
                    bots={bots}
                    trackingRun={trackingRun}
                    fetchFailed={fetchJob?.status === 'failed'}
                    fetchWhen={fetchJob?.finished_at ? new Date(fetchJob.finished_at).toLocaleString() : ''}
                    fetchDetail={fetchJob ? (fetchJob.message || fetchJob.error || '') : ''}
                    fetchText={fetchJob ? [
                        fetchJob.status === 'pending' ? `waiting for the ${fetchLaptop?.label || 'laptop'}${fetchLaptop?.set_up && !fetchLaptop.online ? ' (it is off)' : ''}`
                            : fetchJob.status === 'running' ? `running${fetchJob.laptop ? ` on ${fetchJob.laptop}` : ''}`
                                : fetchJob.status,
                        fetchJob.finished_at ? new Date(fetchJob.finished_at).toLocaleString() : '',
                        fetchJob.status !== 'finished' && !fetchActive ? (fetchJob.message || fetchJob.error || '') : '',
                    ].filter(Boolean).join(' · ') : ''}
                />
            )}
            {selectedStore && isAutoPurchaseOnly && fetchActive && fetchJob?.attention && (
                <AttentionNote text={fetchJob.attention} />
            )}

            {selectedStore && (
            <div className="rounded-xl border border-slate-200 bg-white shadow-card dark:border-slate-800 dark:bg-slate-900 dark:shadow-none">
            <div className={`grid gap-3 p-4 ${showVendorFilter
                ? 'sm:grid-cols-2 @min-[47rem]/orders:grid-cols-[minmax(0,1fr)_12rem_15rem]'
                : 'sm:grid-cols-[minmax(0,1fr)_15rem]'}`}>
                {selectedStore && (
                    <div className={showVendorFilter ? 'min-w-0 sm:col-span-2 @min-[47rem]/orders:col-span-1' : 'min-w-0'}>
                        <Input
                            label="Search"
                            type="search"
                            value={customerSearch}
                            onChange={(e) => setCustomerSearch(e.target.value)}
                            placeholder="Name, email, phone, address, invoice, title, or SKU"
                        />
                    </div>
                )}
                {selectedStore && showVendorFilter && (
                    <div className="min-w-0">
                        <Select
                            label="Vendor"
                            value={vendorFilter}
                            onChange={(e) => chooseVendorFilter(e.target.value)}
                            options={vendorFilterOptions}
                        />
                    </div>
                )}
                {selectedStore && (
                    <div className="min-w-0">
                        <Select
                            label="Status"
                            value={statusFilter}
                            onChange={(e) => setStatusFilter(e.target.value)}
                            options={statusFilterOptions}
                        />
                    </div>
                )}
            </div>
                {selectedStore && (
                    <div className="flex flex-wrap items-center justify-between gap-2 px-4 pb-4 [&_button>svg]:mx-0 [&_button]:whitespace-nowrap @max-[71rem]/orders:[&_button]:px-2 @max-[71rem]/orders:[&_button]:text-[13px]">
                        <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
                        {uploadOnly ? (
                            <Button
                                variant="primary"
                                size="sm"
                                className="w-full justify-center sm:w-auto"
                                onClick={() => loadOrders(false)}
                                disabled={loading || updating}
                                title="Show the orders saved for this store. Add today's orders with Upload orders → Upload today's orders."
                            >
                                <RefreshCw className={`mr-1.5 h-4 w-4 ${loading || updating ? 'animate-spin' : ''}`} />
                                {loading || updating ? 'Fetching…' : 'Fetch'}
                            </Button>
                        ) : isAutoPurchaseOnly ? (
                            <Button
                                variant="primary"
                                size="sm"
                                className="w-full justify-center sm:w-auto"
                                onClick={handleStartFetch}
                                disabled={startingFetch || fetchActive}
                                title={`The ${fetchLaptop?.label || 'worker laptop'} downloads the open orders file from the seller portal`}
                            >
                                <RefreshCw className={`mr-1.5 h-4 w-4 ${startingFetch || fetchActive ? 'animate-spin' : ''}`} />
                                {fetchActive ? (fetchJob?.status === 'running' ? 'Fetching…' : 'Waiting for laptop…') : 'Fetch'}
                            </Button>
                        ) : (
                            <Button
                                variant="primary"
                                size="sm"
                                className="w-full justify-center sm:w-auto"
                                title="Fetch from marketplace"
                                onClick={() => loadOrders(true)}
                                disabled={refreshing}
                            >
                                <RefreshCw className={`mr-1.5 h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} />
                                {refreshing ? 'Fetching…' : 'Fetch'}
                            </Button>
                        )}
                        {hasFetchLaptops && (
                            <Button
                                variant="secondary"
                                size="sm"
                                className="w-full justify-center sm:w-auto"
                                onClick={() => setLaptopsOpen(true)}
                                title="The laptop that downloads this store's orders: set it up or see if it is on"
                            >
                                <Laptop className="mr-1.5 h-4 w-4" />
                                Fetch laptops
                            </Button>
                        )}
                        {hasBuyingLaptop && (
                            <Button
                                variant="secondary"
                                size="sm"
                                className="w-full justify-center sm:w-auto"
                                onClick={() => setBuyingLaptopOpen(true)}
                                title="The laptop that buys the US orders: set it up or see if it is on"
                            >
                                <Laptop className="mr-1.5 h-4 w-4" />
                                Buying laptops
                            </Button>
                        )}
                        {selectedStoreData?.auto_buy_vendor && (
                            <div
                                className={`relative w-full rounded-lg sm:w-auto ${uploadDragOver ? 'ring-2 ring-accent-500 ring-offset-2 ring-offset-white dark:ring-offset-slate-900' : ''}`}
                                title="Click, or drop an orders file here"
                                {...uploadDropProps}
                            >
                                <input
                                    ref={uploadInputRef}
                                    type="file"
                                    accept=".xlsx,.csv"
                                    className="hidden"
                                    onChange={handleUploadFile}
                                />
                                <Button
                                    variant="secondary"
                                    size="sm"
                                    className="w-full justify-center sm:w-auto"
                                    onClick={() => setUploadMenu((v) => !v)}
                                    disabled={uploadingFile}
                                    title="Upload the marketplace orders file yourself"
                                    aria-expanded={uploadMenu}
                                >
                                    <Upload className={`mr-1.5 h-4 w-4 ${uploadingFile ? 'animate-pulse' : ''}`} />
                                    {uploadingFile ? 'Uploading…' : 'Upload orders'}
                                    <ChevronDown className="ml-1 h-4 w-4" />
                                </Button>
                                {uploadMenu && (
                                    <>
                                        <div className="fixed inset-0 z-30" onClick={() => { setUploadMenu(false); setDroppedUpload(null); }} />
                                        <div className="absolute left-0 top-full z-40 mt-1 max-h-[55vh] w-72 max-w-[calc(100vw-4rem)] overflow-y-auto text-sm [&_button]:whitespace-normal! rounded-xl border border-slate-200 bg-white p-1.5 shadow-dropdown dark:border-slate-700 dark:bg-slate-800">
                                            {droppedUpload && (
                                                <p className="px-3 pb-1.5 pt-1 text-xs text-slate-500 dark:text-slate-400">
                                                    <span className="font-medium text-slate-700 dark:text-slate-200">{droppedUpload.name}</span> · choose how to upload it
                                                </p>
                                            )}
                                            <button
                                                type="button"
                                                className="block w-full rounded-lg px-3 py-2 text-left hover:bg-slate-100 dark:hover:bg-slate-700"
                                                onClick={() => pickUploadFile('today')}
                                            >
                                                <span className="block font-medium text-slate-800 dark:text-slate-100">Upload today&apos;s orders</span>
                                                <span className="block text-xs text-slate-500 dark:text-slate-400">
                                                    The full orders file from the marketplace. Only today&apos;s orders are added and checked.
                                                </span>
                                            </button>
                                            <div className="my-1 border-t border-slate-100 dark:border-slate-700" />
                                            <button
                                                type="button"
                                                className="block w-full rounded-lg px-3 py-2 text-left hover:bg-slate-100 dark:hover:bg-slate-700"
                                                onClick={() => pickUploadFile('history')}
                                            >
                                                <span className="block font-medium text-slate-800 dark:text-slate-100">Upload order history</span>
                                                <span className="block text-xs text-slate-500 dark:text-slate-400">
                                                    {hasSalesSheet
                                                        ? 'Completed orders, kept as records. Upload the Export Excel file or the template below. No bot works on them.'
                                                        : 'Completed orders, kept as records. Add Vendor Order ID, Tracking Number and Carrier columns. No bot works on them.'}
                                                </span>
                                            </button>
                                            {hasSalesSheet && !droppedUpload && (
                                                <>
                                                    <div className="my-1 border-t border-slate-100 dark:border-slate-700" />
                                                    <button
                                                        type="button"
                                                        className="block w-full rounded-lg px-3 py-2 text-left hover:bg-slate-100 dark:hover:bg-slate-700"
                                                        onClick={handleDownloadTemplate}
                                                    >
                                                        <span className="block font-medium text-slate-800 dark:text-slate-100">Download template</span>
                                                        <span className="block text-xs text-slate-500 dark:text-slate-400">
                                                            The same sheet as Export Excel, with one example row. For Upload order history.
                                                        </span>
                                                    </button>
                                                </>
                                            )}
                                        </div>
                                    </>
                                )}
                            </div>
                        )}
                        {selectedStoreData?.auto_buy_vendor && (
                            <>
                                <span aria-hidden="true" className="hidden h-6 w-px bg-slate-200 sm:block dark:bg-slate-700" />
                                <div className="relative flex w-full sm:w-auto [&>button:first-child]:rounded-r-none [&>button:nth-child(2)]:rounded-l-none">
                                    <Button
                                        variant="primary"
                                        size="sm"
                                        className="flex-1 justify-center rounded-r-none !bg-emerald-600 hover:!bg-emerald-700 sm:flex-none"
                                        onClick={() => askProcessAll(vendorFiltered && !VENDOR_SPECIAL[vendorFilter] ? vendorFilter : '')}
                                        disabled={processingAll || readyShown.length === 0}
                                        title={`Buy every ${vendorFiltered ? `${autoBuyVendorLabel(vendorFilter) || 'shown'} ` : ''}order that is in profit with no errors, one at a time on the worker laptop. `
                                            + readySummary}
                                    >
                                        <ShoppingCart className="mr-1.5 h-4 w-4" />
                                        {processingAll ? 'Sending…' : 'Process all ready'}
                                    </Button>
                                    <Button
                                        variant="primary"
                                        size="sm"
                                        className="rounded-l-none border-l border-emerald-800/40 !bg-emerald-600 !px-2 hover:!bg-emerald-700"
                                        onClick={() => setProcessAllMenu((v) => !v)}
                                        disabled={processingAll || readyToBuy.length === 0}
                                        title="Process the orders of one vendor"
                                        aria-label="Process all by vendor"
                                        aria-expanded={processAllMenu}
                                    >
                                        <ChevronDown className="h-4 w-4" />
                                    </Button>
                                    {processAllMenu && (
                                        <>
                                            <div className="fixed inset-0 z-30" onClick={() => setProcessAllMenu(false)} />
                                            <div className="absolute left-0 top-full z-40 mt-1 max-h-[55vh] w-72 max-w-[calc(100vw-4rem)] overflow-y-auto text-sm [&_button]:whitespace-normal! rounded-xl border border-slate-200 bg-white p-1.5 shadow-dropdown dark:border-slate-700 dark:bg-slate-800">
                                                <p className="px-3 pb-2 pt-1 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
                                                    {readySummary} Select orders in the table to buy only those.
                                                    {vendorFiltered && ` Across all vendors, ${readyToBuy.length} can be bought now.`}
                                                </p>
                                                <button
                                                    type="button"
                                                    className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-700"
                                                    onClick={() => askProcessAll('')}
                                                >
                                                    <span>All vendors</span>
                                                    <span className="text-xs text-slate-500 dark:text-slate-400">{readyToBuy.length}</span>
                                                </button>
                                                <div className="my-1 border-t border-slate-100 dark:border-slate-700" />
                                                {vendorChoices.map((v) => {
                                                    const n = readyByVendor[v] || 0;
                                                    return (
                                                        <button
                                                            key={v}
                                                            type="button"
                                                            disabled={n === 0}
                                                            className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent dark:text-slate-200 dark:hover:bg-slate-700"
                                                            onClick={() => askProcessAll(v)}
                                                        >
                                                            <span>Only {autoBuyVendorLabel(v) || v}</span>
                                                            <span className="text-xs text-slate-500 dark:text-slate-400">{n}</span>
                                                        </button>
                                                    );
                                                })}
                                            </div>
                                        </>
                                    )}
                                </div>
                            </>
                        )}
                        </div>
                        <div className="grid w-full grid-cols-1 min-[370px]:grid-cols-2 items-center gap-2 sm:flex sm:w-auto sm:flex-wrap @max-[24rem]/orders:[&>button>svg]:hidden @min-[57rem]/orders:@max-[65rem]/orders:[&>button>svg]:hidden">
                            {selectedStoreData?.auto_buy_vendor && (
                            <>
                                <Button
                                    variant="secondary"
                                    size="sm"
                                    className="w-full justify-center sm:w-auto"
                                    onClick={() => handleRecheck(null)}
                                    disabled={recheckingId === 'all' || orders.length === 0}
                                    title="Find catalog mappings again and re-read vendor price and stock for every open order"
                                >
                                    <RefreshCw className={`mr-1.5 h-4 w-4 ${recheckingId === 'all' ? 'animate-spin' : ''}`} />
                                    Recheck all
                                </Button>
                                <Button
                                    variant="secondary"
                                    size="sm"
                                    className="w-full justify-center sm:w-auto"
                                    onClick={() => handleGetTracking(null)}
                                    disabled={gettingTrackingId === 'all'}
                                    title={hasBuyingLaptop
                                        ? 'The buying laptop of this store reads the Amazon and eBay tracking of every purchased order that has none yet (also by itself, twice a day)'
                                        : 'The Tracking Bot reads Amazon AU, Costway AU and eBay AU tracking for every purchased order that has none yet (also runs every 3 hours)'}
                                >
                                    <Truck className={`mr-1.5 h-4 w-4 ${gettingTrackingId === 'all' ? 'animate-pulse' : ''}`} />
                                    {gettingTrackingId === 'all' ? 'Sending…' : 'Get tracking'}
                                </Button>
                                {(['kogan', 'mydeal'].includes((selectedStoreData?.marketplace_code || '').toLowerCase()) || uploadsByFetchLaptop) && (
                                    <Button
                                        variant="secondary"
                                        size="sm"
                                        className="w-full justify-center sm:w-auto"
                                        onClick={() => setUploadAllOpen(true)}
                                        title={`Check the tracking that is ready, then the ${uploadsByFetchLaptop ? 'fetch laptop' : 'Tracking Bot'} uploads it to the marketplace (TBA numbers are never uploaded)`}
                                    >
                                        <UploadCloud className="mr-1.5 h-4 w-4" />
                                        Upload tracking
                                    </Button>
                                )}
                            </>
                        )}
                        <Button
                            variant="secondary"
                            size="sm"
                            className="w-full justify-center sm:w-auto"
                            onClick={() => setExportOpen(true)}
                            disabled={loading || orders.length === 0}
                            title="Choose the days and the status, then download the orders as an Excel file"
                        >
                            <FileDown className="mr-1.5 h-4 w-4" />
                            Export Excel
                        </Button>
                        {(selectedStoreData?.marketplace_code || '').toLowerCase() === 'lasoo' && (
                            <Button
                                variant="secondary"
                                size="sm"
                                className="w-full justify-center sm:w-auto"
                                onClick={handleCreateTestOrder}
                                disabled={creatingTest}
                            >
                                <FlaskConical className="mr-1.5 h-4 w-4" />
                                {creatingTest ? 'Creating…' : 'Create test order'}
                            </Button>
                        )}
                        </div>
                    </div>
                )}
                {(statusTabs.length > 1 || orders.length > 0) && (
                    <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 px-3 py-2 dark:border-slate-800">
                    {statusTabs.length > 1 && (
                    <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label="Order status">
                        {statusTabs.map((t) => {
                            const on = statusFilter === t.value;
                            return (
                                <button
                                    key={t.value}
                                    type="button"
                                    role="tab"
                                    aria-selected={on}
                                    onClick={() => setStatusFilter(t.value)}
                                    className={`inline-flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-sm font-medium whitespace-nowrap transition outline-none focus-visible:ring-2 focus-visible:ring-accent-500 ${
                                        on
                                            ? 'bg-accent-50 text-accent-700 dark:bg-accent-900/40 dark:text-accent-300'
                                            : 'text-slate-600 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-200'
                                    }`}
                                >
                                    {t.label}
                                    <span className={`rounded-full px-1.5 text-xs tabular-nums ${on ? 'bg-accent-600 text-white' : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'}`}>
                                        {t.count}
                                    </span>
                                </button>
                            );
                        })}
                    </div>
                    )}
                    <div className="ml-auto inline-flex shrink-0 rounded-lg bg-slate-100 p-0.5 dark:bg-slate-800" role="group" aria-label="View">
                        {[['table', 'Table', ListIcon, 'Orders with their actions'], ['sheet', 'Sheet', SheetIcon, 'Edit orders like a spreadsheet: type or paste, changes save at once']].map(([v, label, Icon, tip]) => (
                            <button
                                key={v}
                                type="button"
                                aria-pressed={view === v}
                                title={tip}
                                onClick={() => chooseView(v)}
                                className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm font-medium transition outline-none focus-visible:ring-2 focus-visible:ring-accent-500 ${
                                    view === v
                                        ? 'bg-white text-slate-900 shadow-sm dark:bg-slate-700 dark:text-white'
                                        : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                                }`}
                            >
                                <Icon className="h-4 w-4" />
                                {label}
                            </button>
                        ))}
                    </div>
                    </div>
                )}
            </div>
            )}

            <FetchLaptops
                open={laptopsOpen}
                storeName={selectedStoreData?.name || ''}
                onClose={() => setLaptopsOpen(false)}
                onChanged={() => {
                    const store = selectedStore;
                    getOrdersFetch(store).then((res) => { if (isCurrentStore(store)) takeBotStatus(res.data); }).catch(() => {});
                }}
            />
            <BuyingLaptop open={buyingLaptopOpen} storeId={selectedStore} onClose={() => setBuyingLaptopOpen(false)} />
            <ConfirmModal
                open={!!processOrderRow}
                onClose={() => setProcessOrderRow(null)}
                onConfirm={confirmProcess}
                loading={!!processingId}
                variant={processForce ? 'danger' : 'primary'}
                title={processForce ? forceText(processOrderRow?.purchase_check).title : 'Buy this order?'}
                confirmLabel={processForce ? 'Force process' : 'Process'}
                message={processOrderRow ? (() => {
                    const c = processOrderRow.purchase_check || {};
                    const cur = (v) => (v == null ? '—' : `${v < 0 ? '-' : ''}A$${(Math.abs(v) / 100).toFixed(2)}`);
                    const items = (c.lines || []).map((l) => `${l.quantity} × ${l.sku}`).join(', ');
                    const forced = processForce ? forceText(c) : {};
                    return (forced.loss ? `This order LOSES ${cur(Math.abs(c.earning_cents || 0))}. ` : '')
                        + (forced.late ? 'The delivery is later than the limit: the bot takes the earliest one the vendor offers, whatever the date. ' : '')
                        + (forced.late && !forced.loss ? 'It still stops if the order would make a loss. ' : '')
                        + `Order ${processOrderRow.invoice_number}: buy ${items} from ${autoBuyVendorsLabel([(c.lines || []).find((l) => l.auto_buy_vendor)?.auto_buy_vendor || selectedStoreData?.auto_buy_vendor])} `
                        + `on the worker laptop and ship to ${customerName(processOrderRow)}. Cost ${cur(c.cost_cents)}, `
                        + `shipping ${cur(c.shipping_cents ?? 0)}, earning ${cur(c.earning_cents)}. The laptop stops if the vendor price went up.`
                        + (c.bought_before ? ` ${c.purchase_error}` : c.purchase_error ? ` Last attempt: ${c.purchase_error}` : '');
                })() : ''}
            />

            <ConfirmModal
                open={!!stopOrderRow}
                onClose={() => setStopOrderRow(null)}
                onConfirm={confirmStop}
                loading={!!stoppingId}
                variant="danger"
                title="Stop buying this order?"
                confirmLabel="Stop"
                message={stopOrderRow
                    ? `Order ${stopOrderRow.invoice_number}: the worker laptop closes the bot within a few seconds. `
                      + 'If it already paid or placed the order, it still shows as Purchased and is not bought again. '
                      + 'Check the vendor account before you process it again.'
                    : ''}
            />

            <ConfirmModal
                open={processAllOpen}
                onClose={() => setProcessAllOpen(false)}
                onConfirm={confirmProcessAll}
                loading={processingAll}
                variant="primary"
                title={processSelected ? `Process ${selectedIds.length} selected order${selectedIds.length === 1 ? '' : 's'}?`
                    : processAllVendor ? `Process all ${autoBuyVendorLabel(processAllVendor) || processAllVendor} orders?` : 'Process all orders?'}
                confirmLabel={`Process ${processAllList.length} order${processAllList.length === 1 ? '' : 's'}`}
                message={`Buy ${processAllList.length} ${processAllVendor ? `${autoBuyVendorLabel(processAllVendor) || processAllVendor} ` : ''}order${processAllList.length === 1 ? '' : 's'} that ${processAllList.length === 1 ? 'is' : 'are'} in profit with no errors `
                    + `(total earning A$${(readyEarning / 100).toFixed(2)}). The worker laptop buys them one at a time and stops on any `
                    + 'order whose vendor price went up. Orders at a loss or with errors are skipped.'
                    + (processSelected && processAllList.length < selectedIds.length
                        ? ` ${selectedIds.length - processAllList.length} selected order(s) are not ready to buy and are skipped.` : '')}
            />

            {!storesLoading && stores.length === 0 && (
                <EmptyState
                    icon={StoreIcon}
                    title="No managed stores yet"
                    description='Create a store with the "Managed store" option, or choose an Auto buying vendor on a store’s Auto Purchasing step, to see its orders here.'
                />
            )}

            {selectedStore && canSelect && selectedIds.length > 0 && (
                <div className="pointer-events-none fixed right-3 bottom-5 z-40 flex w-[100cqw] justify-center sm:right-5 lg:right-8">
                    <div className="pointer-events-auto flex max-w-full flex-wrap items-center justify-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm shadow-dropdown dark:border-slate-700 dark:bg-slate-800 [&_button>svg]:mr-0">
                        <span className="mr-1 font-medium text-slate-800 dark:text-slate-100">
                            {selectedIds.length} selected
                        </span>
                        {filteredOrders.length > selectedIds.length && filteredOrders.length > pagedOrders.length && (
                            <button
                                type="button"
                                onClick={() => setSelectedIds(filteredOrders.map((o) => o.id))}
                                className="rounded-lg px-2 py-1.5 text-xs font-medium text-accent-600 hover:bg-slate-100 dark:text-accent-400 dark:hover:bg-slate-700"
                            >
                                Select all {filteredOrders.length}
                            </button>
                        )}
                        <Button
                            variant="primary"
                            size="sm"
                            className="!bg-emerald-600 hover:!bg-emerald-700"
                            onClick={askProcessSelected}
                            disabled={processingAll || selectedReady === 0}
                            title="Buy the selected orders that are ready to buy, one at a time on the worker laptop"
                        >
                            <ShoppingCart className="mr-1.5 h-4 w-4" />
                            Process selected ({selectedReady})
                        </Button>
                        <Button
                            variant="secondary"
                            size="sm"
                            onClick={recheckSelected}
                            disabled={!!bulkBusy}
                            title="Re-read vendor price and stock for the selected open orders"
                        >
                            <RefreshCw className={`mr-1.5 h-4 w-4 ${bulkBusy === 'recheck' ? 'animate-spin' : ''}`} />
                            Recheck selected
                        </Button>
                        <Button
                            variant="secondary"
                            size="sm"
                            onClick={trackSelected}
                            disabled={!!bulkBusy || selectedTrackable === 0}
                            title="The laptop reads tracking for the selected purchased orders"
                        >
                            <Truck className={`mr-1.5 h-4 w-4 ${bulkBusy === 'tracking' ? 'animate-pulse' : ''}`} />
                            Get tracking ({selectedTrackable})
                        </Button>
                        <button
                            type="button"
                            onClick={() => setSelectedIds([])}
                            className="ml-1 inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-700 dark:hover:text-white"
                        >
                            <X className="h-3.5 w-3.5" /> Clear selection
                        </button>
                    </div>
                </div>
            )}

            {selectedStore && (
                <div className="rounded-xl border border-slate-200 bg-white shadow-card dark:border-slate-800 dark:bg-slate-900 dark:shadow-none">
                    {loading ? (
                        <div className="divide-y divide-slate-100 dark:divide-slate-800" aria-busy="true" aria-label="Loading orders">
                            {[0, 1, 2, 3, 4, 5].map((n) => (
                                <div key={n} className="flex animate-pulse items-center gap-4 px-4 py-4">
                                    <div className="h-4 w-4 rounded bg-slate-200 dark:bg-slate-800" />
                                    <div className="w-28 space-y-2"><div className="h-3.5 rounded bg-slate-200 dark:bg-slate-800" /><div className="h-3 w-20 rounded bg-slate-100 dark:bg-slate-800/60" /></div>
                                    <div className="w-40 space-y-2"><div className="h-3.5 rounded bg-slate-200 dark:bg-slate-800" /><div className="h-3 w-16 rounded bg-slate-100 dark:bg-slate-800/60" /></div>
                                    <div className="hidden h-3.5 w-20 rounded bg-slate-200 sm:block dark:bg-slate-800" />
                                    <div className="ml-auto hidden h-5 w-24 rounded-full bg-slate-200 md:block dark:bg-slate-800" />
                                    <div className="hidden h-3.5 w-28 rounded bg-slate-200 md:block dark:bg-slate-800" />
                                </div>
                            ))}
                        </div>
                    ) : filteredOrders.length === 0 && !sheetFilterOn ? (
                        <p className="px-4 py-6 text-sm text-slate-500 dark:text-slate-400">
                            {orders.length === 0
                                ? uploadOnly
                                    ? `No orders yet. This is an auto-purchase store (Auto buy: ${autoBuyVendorsLabel(selectedStoreData?.auto_buy_vendors?.length ? selectedStoreData.auto_buy_vendors : [selectedStoreData?.auto_buy_vendor])}). Use Upload orders → Upload today's orders with the ${selectedStoreData?.marketplace_name || 'marketplace'} orders file${marketplaceCode === 'reverb' ? ', or set up a laptop that fetches them with Fetch laptops' : ''}.`
                                    : isAutoPurchaseOnly
                                    ? `No orders yet. This is an auto-purchase store (Auto buy: ${autoBuyVendorsLabel(selectedStoreData?.auto_buy_vendors?.length ? selectedStoreData.auto_buy_vendors : [selectedStoreData?.auto_buy_vendor])}). Click Fetch to download the orders file with the worker laptop, or use Upload orders to upload today's orders or your order history.`
                                    : 'No orders yet. Use “Fetch from marketplace” to pull the latest orders.'
                                : customerSearch.trim() && statusFilter && statusFilter !== 'all'
                                  ? `No orders match “${customerSearch.trim()}” with this status filter.`
                                  : customerSearch.trim()
                                    ? `No orders match “${customerSearch.trim()}”.`
                                    : 'No orders match this status filter.'}
                        </p>
                    ) : (
                        <>
                            {view === 'sheet' ? (
                                <OrdersSheet
                                    orders={pagedOrders}
                                    onSave={saveSheet}
                                    statusText={statusText}
                                    usDates={isUsStore}
                                    etsy={marketplaceCode === 'etsy'}
                                    rowOffset={pageStart}
                                    allOrders={baseFilteredOrders}
                                    colFilters={colFilters}
                                    onColFilters={changeColFilters}
                                    actions={{
                                        autoBuy: !!selectedStoreData?.auto_buy_vendor,
                                        marketShip: pagedOrders.some((o) => !isFileOrder(o)),
                                        canRefund: canPartialRefund,
                                        canCancel,
                                        isFile: isFileOrder,
                                        canItemId: storeVendors.some((v) => ['amazon', 'ebay'].includes(v)),
                                        itemLines: (o) => itemIdLines(o, storeVendors),
                                        itemId: openItemIds,
                                        recheck: handleRecheck,
                                        process: askProcess,
                                        force: askForce,
                                        stop: setStopOrderRow,
                                        markPurchased,
                                        recheckOrderId: handleRecheckOrderId,
                                        getTracking: handleGetTracking,
                                        uploadTracking: handleUploadTracking,
                                        markUploaded: handleMarkUploaded,
                                        ship: setShippingOrder,
                                        complete: handleComplete,
                                        refund: setRefundOrderRow,
                                        cancel: setCancelOrderRow,
                                        busy: { recheckingId, processingId, stoppingId, markingPurchasedId, recheckingOrderIdId, gettingTrackingId, uploadingTrackingId, markingUploadedId, completingId },
                                    }}
                                />
                            ) : (<>
                            {/* Mobile cards */}
                            <ul className="divide-y divide-slate-100 md:hidden dark:divide-slate-800">
                                {pagedOrders.map((o) => {
                                    const currency = o.details?.totals?.currency || 'AUD';
                                    const orderedAt = placedAt(o, isUsStore);
                                    const tickets = Array.isArray(o.related_tickets) ? o.related_tickets : [];
                                    const primaryTicket = tickets[0] || null;
                                    const terminal = ['cancelled', 'refunded', 'shipping_complete'].includes(o.status);
                                    return (
                                        <li key={o.id} className={`px-4 py-4 ${selectedSet.has(o.id) ? 'bg-accent-50/60 dark:bg-slate-800/60' : ''}`}>
                                            <div className="flex items-start justify-between gap-3">
                                                {canSelect && (
                                                    <input
                                                        type="checkbox"
                                                        aria-label={`Select order ${o.invoice_number || o.external_order_key || ''}`}
                                                        className="mt-1 h-4 w-4 shrink-0 rounded border-slate-300 accent-accent-600"
                                                        checked={selectedSet.has(o.id)}
                                                        onChange={() => toggleSelected(o.id)}
                                                    />
                                                )}
                                                <div className="min-w-0 flex-1">
                                                    <p className="font-medium text-slate-900 dark:text-slate-100">
                                                        {o.invoice_number || o.external_order_key || '—'}
                                                    </p>
                                                    {o.shopify_admin_url && (
                                                        <a
                                                            href={o.shopify_admin_url}
                                                            target="_blank"
                                                            rel="noreferrer"
                                                            className="mt-0.5 inline-flex items-center gap-1 text-xs text-accent-600 hover:underline dark:text-accent-400"
                                                        >
                                                            <ExternalLink className="h-3 w-3" />
                                                            View on Shopify
                                                        </a>
                                                    )}
                                                    {(o.vendor_pos || []).map(po => <p key={po.vendor_id} className="mt-1 break-all text-xs text-slate-500 dark:text-slate-400">Vendor PO: {po.number}{po.vendor_reference ? ` · Vendor order: ${po.vendor_reference}` : ''}{po.tracking_number ? ` · Tracking: ${po.tracking_number}` : ''}</p>)}
                                                    <p className="mt-0.5 truncate text-sm text-slate-600 dark:text-slate-300">
                                                        {customerName(o)}
                                                    </p>
                                                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                                                        {itemsSummary(o)} · {formatDate(orderedAt, orderDateTz)}
                                                    </p>
                                                </div>
                                                <div className="shrink-0 text-right">
                                                    <p className="text-sm font-semibold tabular-nums text-slate-900 dark:text-slate-100">
                                                        {money(o.details?.totals?.totalCents ?? o.total_amount_cents, currency)}
                                                    </p>
                                                    {!fourStatuses && (
                                                        <span className={`mt-1 inline-block rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLES[o.status] || STATUS_STYLES.new}`}>
                                                            {STATUS_LABELS[o.status] || o.status}
                                                        </span>
                                                    )}
                                                    {Number(o.refunded_amount_cents) > 0 && (
                                                        <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">
                                                            {money(o.refunded_amount_cents, currency)} refunded
                                                        </p>
                                                    )}
                                                </div>
                                            </div>
                                            {showTracking && o.tracking && (
                                                <div className="mt-2">
                                                    <TrackingCell order={o} onReplace={(order, tracking) => setTrackingEdit({ order, tracking })} onGet={handleGetTracking} gettingId={gettingTrackingId} onUpload={handleUploadTracking} uploadingId={uploadingTrackingId} onMarkUploaded={handleMarkUploaded} markButton={isUsStore} markingUploadedId={markingUploadedId} trackingOnline={bots?.tracking ? !!bots.tracking.online : null} />
                                                </div>
                                            )}
                                            {/* The purchase badge can be long, so it gets its own full-width row. */}
                                            {fourStatuses ? (
                                                <div className="mt-2">
                                                    <UsStatusSummary order={o} newerDay={!!trackingArrival(o)} action={itemIdButton(o, { small: true })} />
                                                </div>
                                            ) : o.purchase_check && (
                                                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                                                    <PurchaseCheckBadge check={o.purchase_check} newerDay={!!trackingArrival(o)} />
                                                    {itemIdButton(o, { small: true })}
                                                </div>
                                            )}
                                            <div className="mt-3 flex flex-wrap items-center gap-2">
                                                {primaryTicket ? (
                                                    <button
                                                        type="button"
                                                        onClick={() => openTicket(primaryTicket.id)}
                                                        className="inline-flex min-h-10 items-center gap-1 rounded-md bg-sky-50 px-3 text-xs font-medium text-sky-700 dark:bg-sky-900/30 dark:text-sky-300"
                                                    >
                                                        <MessageSquare className="h-3.5 w-3.5" />
                                                        Ticket
                                                    </button>
                                                ) : null}
                                                {!isFileOrder(o) && (<>
                                                <button
                                                    type="button"
                                                    className="inline-flex min-h-10 items-center gap-1 rounded-md border border-slate-200 px-3 text-xs font-medium text-slate-600 disabled:opacity-40 dark:border-slate-700 dark:text-slate-300"
                                                    onClick={() => setShippingOrder(o)}
                                                    disabled={terminal}
                                                >
                                                    <Truck className="h-3.5 w-3.5" />
                                                    Ship
                                                </button>
                                                <button
                                                    type="button"
                                                    className="inline-flex min-h-10 items-center gap-1 rounded-md border border-slate-200 px-3 text-xs font-medium text-emerald-700 disabled:opacity-40 dark:border-slate-700 dark:text-emerald-400"
                                                    onClick={() => handleComplete(o)}
                                                    disabled={completingId === o.id || o.shipping_status !== 'submitted'}
                                                >
                                                    <CheckCircle2 className="h-3.5 w-3.5" />
                                                    Done
                                                </button>
                                                {canPartialRefund && (
                                                    <button
                                                        type="button"
                                                        className="inline-flex min-h-10 items-center gap-1 rounded-md border border-slate-200 px-3 text-xs font-medium text-amber-700 disabled:opacity-40 dark:border-slate-700 dark:text-amber-300"
                                                        onClick={() => setRefundOrderRow(o)}
                                                        disabled={['cancelled', 'refunded'].includes(o.status)}
                                                    >
                                                        <BadgePercent className="h-3.5 w-3.5" />
                                                        Refund
                                                    </button>
                                                )}
                                                {canCancel && (
                                                    <button
                                                        type="button"
                                                        className="inline-flex min-h-10 items-center gap-1 rounded-md border border-slate-200 px-3 text-xs font-medium text-rose-600 disabled:opacity-40 dark:border-slate-700"
                                                        onClick={() => setCancelOrderRow(o)}
                                                        disabled={terminal}
                                                    >
                                                        <Ban className="h-3.5 w-3.5" />
                                                        Cancel
                                                    </button>
                                                )}
                                                </>)}
                                                <button
                                                    type="button"
                                                    className="inline-flex min-h-10 flex-1 items-center justify-center gap-1 rounded-md bg-slate-100 px-3 text-xs font-medium text-slate-700 dark:bg-slate-800 dark:text-slate-200"
                                                    onClick={() => setExpandedId(expandedId === o.id ? null : o.id)}
                                                >
                                                    {expandedId === o.id ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                                                    {expandedId === o.id ? 'Hide details' : 'Details'}
                                                </button>
                                            </div>
                                            {expandedId === o.id && (
                                                <div className="mt-3 border-t border-slate-100 pt-3 dark:border-slate-800">
                                                    <OrderDetailPanel order={o} orderIdLabel={orderIdLabel} dateTimeZone={orderDateTz} onOpenTicket={openTicket} onRecheck={selectedStoreData?.auto_buy_vendor ? handleRecheck : null} recheckingId={recheckingId} onProcess={selectedStoreData?.auto_buy_vendor ? askProcess : null} onForce={selectedStoreData?.auto_buy_vendor ? askForce : null} processingId={processingId} onStop={setStopOrderRow} stoppingId={stoppingId} onSaveVendorNumber={selectedStoreData?.auto_buy_vendor ? saveVendorNumber : null} savingVendorNumberId={savingVendorNumberId} onRecheckOrderId={selectedStoreData?.auto_buy_vendor ? handleRecheckOrderId : null} recheckingOrderIdId={recheckingOrderIdId} onReplaceTracking={(ord, t) => setTrackingEdit({ order: ord, tracking: t })} onUploadTracking={handleUploadTracking} uploadingTrackingId={uploadingTrackingId} onMarkPurchased={selectedStoreData?.auto_buy_vendor ? markPurchased : null} markingPurchasedId={markingPurchasedId} onMarkUploaded={handleMarkUploaded} markButton={isUsStore} markingUploadedId={markingUploadedId} itemIdButton={itemIdButton(o)} />
                                                </div>
                                            )}
                                        </li>
                                    );
                                })}
                            </ul>

                            {/* Desktop table: Vendor PO and Ticket columns only show when an order shown uses them. */}
                            <div className="hidden overflow-clip rounded-xl md:block">
                                <table className="w-full table-fixed text-left text-sm">
                                    <colgroup>
                                        {canSelect && <col className="w-7 @min-[50rem]/orders:w-8 @min-[72rem]/orders:w-11" />}
                                        <col />
                                        {showVendorPo && <col className="w-[7.5%] @min-[72rem]/orders:w-[9%]" />}
                                        <col />
                                        <col className={denseTable ? 'w-[8%] @min-[72rem]/orders:w-[10%]' : 'w-[11%] @max-[50rem]/orders:w-[9%]'} />
                                        <col className="w-[clamp(4.75rem,9cqw,9rem)]" />
                                        <col className={!showTracking ? 'w-[24%]' : denseTable ? 'w-[14.5%]' : 'w-[clamp(7rem,18cqw,28rem)]'} />
                                        {showTracking && <col className={denseTable ? 'w-[19%]' : 'w-[clamp(9rem,22cqw,25rem)]'} />}
                                        {showTicketCol && <col className="w-10 @min-[50rem]/orders:w-12 @min-[72rem]/orders:w-20" />}
                                        <col className="w-14 @min-[50rem]/orders:w-[4.5rem] @min-[72rem]/orders:w-20" />
                                    </colgroup>
                                    <thead className="bg-slate-50 text-xs font-medium text-slate-500 dark:bg-slate-800/80 dark:text-slate-400">
                                        <tr className="whitespace-nowrap">
                                            {canSelect && (
                                                <th className="py-2.5 text-center">
                                                    <input
                                                        type="checkbox"
                                                        aria-label="Select all orders shown"
                                                        title="Select all orders shown"
                                                        className="h-4 w-4 rounded border-slate-300 accent-accent-600"
                                                        checked={allVisibleSelected}
                                                        ref={(el) => { if (el) el.indeterminate = someVisibleSelected; }}
                                                        onChange={toggleAllVisible}
                                                    />
                                                </th>
                                            )}
                                            <th className="px-1 py-2.5 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3 font-medium" title={orderIdLabel}>Order</th>
                                            {showVendorPo && <th className="px-1 py-2.5 font-medium"><span className="hidden @min-[65rem]/orders:inline">Vendor </span>PO</th>}
                                            <th className="px-1 py-2.5 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3 font-medium">Customer</th>
                                            <th className="px-1 py-2.5 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3 font-medium">Source</th>
                                            <th className="px-1 py-2.5 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3 text-right font-medium">Total</th>
                                            <th className="px-1 py-2.5 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3 font-medium">Status</th>
                                            {showTracking && <th className="px-1 py-2.5 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3 font-medium">Tracking</th>}
                                            {showTicketCol && <th className="text-center font-medium">Ticket</th>}
                                            <th className="sticky right-0 z-10 bg-slate-50 px-1 py-2.5 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3 text-right font-medium dark:bg-slate-800">Actions</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {pagedOrders.map((o) => {
                                            const currency = o.details?.totals?.currency || 'AUD';
                                            const orderedAt = placedAt(o, isUsStore);
                                            const tickets = Array.isArray(o.related_tickets) ? o.related_tickets : [];
                                            const primaryTicket = tickets[0] || null;
                                            const invoice = o.invoice_number || o.external_order_key || '—';
                                            const date = formatDate(orderedAt, orderDateTz);
                                            const flags = [o.is_history && 'History', o.environment !== 'production' && o.environment].filter(Boolean);
                                            const total = money(o.details?.totals?.totalCents ?? o.total_amount_cents, currency);
                                            const pos = o.vendor_pos || [];
                                            const refunded = Number(o.refunded_amount_cents) > 0 ? (
                                                <span className="text-amber-700 dark:text-amber-300"> · {money(o.refunded_amount_cents, currency)} refunded</span>
                                            ) : null;
                                            return (
                                                <Fragment key={o.id}>
                                                    <tr className={`border-t border-slate-100 h-[4.5rem] align-middle transition-colors hover:bg-slate-50/70 dark:border-slate-800 dark:hover:bg-slate-800/30 ${selectedSet.has(o.id) ? 'bg-accent-50/60 dark:bg-slate-800/60' : ''}`}>
                                                        {canSelect && (
                                                            <td className="text-center">
                                                                <input
                                                                    type="checkbox"
                                                                    aria-label={`Select order ${o.invoice_number || o.external_order_key || ''}`}
                                                                    className="h-4 w-4 rounded border-slate-300 accent-accent-600"
                                                                    checked={selectedSet.has(o.id)}
                                                                    onChange={() => toggleSelected(o.id)}
                                                                />
                                                            </td>
                                                        )}
                                                        <td className="px-1 py-2 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3 font-semibold tabular-nums text-slate-900 dark:text-slate-100">
                                                            <div className="flex items-center gap-1">
                                                                <span className="truncate" title={invoice}>{invoice}</span>
                                                                {o.shopify_admin_url && (
                                                                    <a href={o.shopify_admin_url} target="_blank" rel="noreferrer"
                                                                        title={`Shopify ${o.shopify_order_name || ''}`} className="shrink-0 text-accent-600 dark:text-accent-400">
                                                                        <ExternalLink className="h-3.5 w-3.5" />
                                                                    </a>
                                                                )}
                                                            </div>
                                                            <p className="mt-0.5 truncate text-xs font-normal text-slate-500 dark:text-slate-400" title={[...flags, date].join(' · ')}>
                                                                {flags.length > 0 && <span className="font-medium text-amber-700 dark:text-amber-300">{flags.join(' · ')} · </span>}
                                                                {date}
                                                            </p>
                                                        </td>
                                                        {showVendorPo && (
                                                            <td className="px-1 text-xs text-slate-700 dark:text-slate-300">
                                                                <p className="truncate" title={pos.map(po => po.number).join(', ')}>{pos[0]?.number || '—'}</p>
                                                                <p className="truncate text-slate-500 dark:text-slate-400">
                                                                    {pos.length > 1 ? `+${pos.length - 1} more` : pos[0]?.vendor_reference || pos[0]?.tracking_number}
                                                                </p>
                                                            </td>
                                                        )}
                                                        <td className="px-1 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3">
                                                            <p className="truncate font-medium text-slate-900 dark:text-slate-100" title={customerName(o)}>{customerName(o)}</p>
                                                            <p className="mt-0.5 truncate text-xs text-slate-500 dark:text-slate-400" title={o.details?.customer?.email}>
                                                                {itemsSummary(o)}
                                                            </p>
                                                        </td>
                                                        <td className="px-1 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3">
                                                            <SourceLinkCell order={o} />
                                                        </td>
                                                        <td className="px-1 text-right font-medium tabular-nums text-slate-900 dark:text-slate-100 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3">
                                                            <p className="truncate" title={total}>{total}</p>
                                                        </td>
                                                        <td className="px-1 py-1.5 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3">
                                                            {fourStatuses ? (
                                                                <UsStatusSummary order={o} newerDay={!!trackingArrival(o)} extra={refunded} action={itemIdButton(o, { small: true })} />
                                                            ) : (
                                                                <PurchaseStatusSummary
                                                                    newerDay={!!trackingArrival(o)}
                                                                    check={o.purchase_check}
                                                                    statusLabel={STATUS_LABELS[o.status] || o.status}
                                                                    statusTone={['cancelled', 'refunded'].includes(o.status) ? 'red' : o.status === 'shipping_complete' ? 'green' : 'grey'}
                                                                    extra={refunded}
                                                                    action={itemIdButton(o, { small: true })}
                                                                />
                                                            )}
                                                        </td>
                                                        {showTracking && (
                                                            <td className="px-1 py-2 @min-[50rem]/orders:px-2 @min-[72rem]/orders:px-3">
                                                                <div className="@container/tracking">
                                                                    <TrackingCell onShowAll={() => setExpandedId(o.id)} order={o} onReplace={(order, tracking) => setTrackingEdit({ order, tracking })} onGet={handleGetTracking} gettingId={gettingTrackingId} onUpload={handleUploadTracking} uploadingId={uploadingTrackingId} onMarkUploaded={handleMarkUploaded} markButton={isUsStore} markingUploadedId={markingUploadedId} trackingOnline={bots?.tracking ? !!bots.tracking.online : null} />
                                                                </div>
                                                            </td>
                                                        )}
                                                        {showTicketCol && <td className="text-center">
                                                            {primaryTicket ? (
                                                                <button
                                                                    type="button"
                                                                    aria-label={`Open ticket (${tickets.length} total, ${primaryTicket.unread_count || 0} unread)`}
                                                                    title={primaryTicket.subject || 'Open ticket'}
                                                                    onClick={() => openTicket(primaryTicket.id)}
                                                                    className="inline-flex max-w-full items-center gap-1 rounded-full bg-accent-50 px-1 py-1 text-xs font-medium text-accent-700 hover:bg-accent-100 dark:bg-accent-900/30 dark:text-accent-300 dark:hover:bg-accent-900/50"
                                                                >
                                                                    <MessageSquare className="h-3.5 w-3.5 shrink-0" />
                                                                    <span className="hidden truncate @min-[72rem]/orders:inline">{tickets.length > 1 ? `${tickets.length} tickets` : 'Open'}</span>
                                                                    {primaryTicket.unread_count > 0 && (
                                                                        <span className="truncate font-semibold">{primaryTicket.unread_count}</span>
                                                                    )}
                                                                </button>
                                                            ) : (
                                                                <span className="text-xs text-slate-400">—</span>
                                                            )}
                                                        </td>}
                                                        <td className="sticky right-0 z-10 bg-white pr-1 @min-[50rem]/orders:pr-3 dark:bg-slate-900">
                                                            <div className="flex items-center justify-end gap-0.5">
                                                                {!isFileOrder(o) && (
                                                                    <DropdownMenu
                                                                        title="Order actions"
                                                                        aria-label="Order actions"
                                                                        minWidth={230}
                                                                        triggerClassName="rounded-lg p-1 text-slate-500 hover:bg-slate-100 dark:text-slate-400 @min-[50rem]/orders:p-1.5 hover:text-slate-800 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                                                                        trigger={<MoreHorizontal className="h-4 w-4" />}
                                                                        items={[
                                                                            {
                                                                                label: 'Submit shipping / tracking',
                                                                                icon: <Truck className="h-4 w-4" />,
                                                                                disabled: ['cancelled', 'refunded', 'shipping_complete'].includes(o.status),
                                                                                onClick: () => setShippingOrder(o),
                                                                            },
                                                                            {
                                                                                label: 'Mark shipping complete',
                                                                                icon: <CheckCircle2 className="h-4 w-4" />,
                                                                                title: 'Only after shipping was submitted',
                                                                                disabled: completingId === o.id || o.shipping_status !== 'submitted',
                                                                                onClick: () => handleComplete(o),
                                                                            },
                                                                            (canPartialRefund || canCancel) && { divider: true },
                                                                            canPartialRefund && {
                                                                                label: 'Refund…',
                                                                                icon: <BadgePercent className="h-4 w-4" />,
                                                                                disabled: ['cancelled', 'refunded'].includes(o.status),
                                                                                onClick: () => setRefundOrderRow(o),
                                                                            },
                                                                            canCancel && {
                                                                                label: 'Cancel order…',
                                                                                icon: <Ban className="h-4 w-4" />,
                                                                                danger: true,
                                                                                disabled: ['cancelled', 'refunded', 'shipping_complete'].includes(o.status),
                                                                                onClick: () => setCancelOrderRow(o),
                                                                            },
                                                                        ]}
                                                                    />
                                                                )}
                                                                <button
                                                                    type="button"
                                                                    title={expandedId === o.id ? 'Hide order details' : 'Show full order details'}
                                                                    aria-expanded={expandedId === o.id}
                                                                    className="rounded-lg p-1 text-slate-500 hover:bg-slate-100 dark:text-slate-400 @min-[50rem]/orders:p-1.5 hover:text-slate-800 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                                                                    onClick={() => setExpandedId(expandedId === o.id ? null : o.id)}
                                                                >
                                                                    {expandedId === o.id ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
                                                                </button>
                                                            </div>
                                                        </td>
                                                    </tr>
                                                    {expandedId === o.id && (
                                                        <tr className="border-t border-slate-100 bg-slate-50/60 dark:border-slate-800 dark:bg-slate-800/40">
                                                            <td colSpan={desktopColCount} className="px-4 py-4">
                                                                <OrderDetailPanel order={o} orderIdLabel={orderIdLabel} dateTimeZone={orderDateTz} onOpenTicket={openTicket} onRecheck={selectedStoreData?.auto_buy_vendor ? handleRecheck : null} recheckingId={recheckingId} onProcess={selectedStoreData?.auto_buy_vendor ? askProcess : null} onForce={selectedStoreData?.auto_buy_vendor ? askForce : null} processingId={processingId} onStop={setStopOrderRow} stoppingId={stoppingId} onSaveVendorNumber={selectedStoreData?.auto_buy_vendor ? saveVendorNumber : null} savingVendorNumberId={savingVendorNumberId} onRecheckOrderId={selectedStoreData?.auto_buy_vendor ? handleRecheckOrderId : null} recheckingOrderIdId={recheckingOrderIdId} onReplaceTracking={(ord, t) => setTrackingEdit({ order: ord, tracking: t })} onUploadTracking={handleUploadTracking} uploadingTrackingId={uploadingTrackingId} onMarkPurchased={selectedStoreData?.auto_buy_vendor ? markPurchased : null} markingPurchasedId={markingPurchasedId} onMarkUploaded={handleMarkUploaded} markButton={isUsStore} markingUploadedId={markingUploadedId} itemIdButton={itemIdButton(o)} />
                                                            </td>
                                                        </tr>
                                                    )}
                                                </Fragment>
                                            );
                                        })}
                                    </tbody>
                                </table>
                            </div>
                            </>)}
                            <div className="flex flex-col gap-3 border-t border-slate-100 px-4 py-3 text-sm sm:flex-row sm:items-center sm:justify-between dark:border-slate-800">
                                <p className="text-slate-500 dark:text-slate-400">
                                    Showing <span className="font-medium tabular-nums text-slate-800 dark:text-slate-200">{pageStart + 1}–{pageStart + pagedOrders.length}</span>
                                    {' '}of <span className="font-medium tabular-nums text-slate-800 dark:text-slate-200">{filteredOrders.length}</span> orders
                                    {updating && (
                                        <span className="ml-3 inline-flex items-center gap-1 text-xs text-slate-400">
                                            <RefreshCw className="h-3 w-3 animate-spin" /> Updating…
                                        </span>
                                    )}
                                </p>
                                <div className="flex flex-wrap items-center gap-3">
                                    <label className="flex items-center gap-2 text-slate-500 dark:text-slate-400">
                                        Rows
                                        <div className="w-20">
                                            <Select
                                                aria-label="Orders per page"
                                                value={String(pageSize)}
                                                onChange={(e) => choosePageSize(Number(e.target.value))}
                                                options={PAGE_SIZES.map((n) => ({ value: String(n), label: String(n) }))}
                                            />
                                        </div>
                                    </label>
                                    {pageCount > 1 && (
                                        <nav className="flex items-center gap-1" aria-label="Pages">
                                            <button
                                                type="button"
                                                onClick={() => setPage(currentPage - 1)}
                                                disabled={currentPage === 1}
                                                aria-label="Previous page"
                                                className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-slate-600 hover:bg-slate-100 disabled:opacity-40 disabled:hover:bg-transparent dark:text-slate-300 dark:hover:bg-slate-800"
                                            >
                                                <ChevronLeft className="h-4 w-4" />
                                            </button>
                                            {pageNumbers(currentPage, pageCount).map((n, i) => (n === '…' ? (
                                                <span key={`gap${i}`} className="px-1 text-slate-400">…</span>
                                            ) : (
                                                <button
                                                    key={n}
                                                    type="button"
                                                    onClick={() => setPage(n)}
                                                    aria-current={n === currentPage ? 'page' : undefined}
                                                    className={`h-8 min-w-8 rounded-lg px-2 text-sm font-medium tabular-nums ${
                                                        n === currentPage
                                                            ? 'bg-accent-600 text-white'
                                                            : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800'
                                                    }`}
                                                >
                                                    {n}
                                                </button>
                                            )))}
                                            <button
                                                type="button"
                                                onClick={() => setPage(currentPage + 1)}
                                                disabled={currentPage === pageCount}
                                                aria-label="Next page"
                                                className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-slate-600 hover:bg-slate-100 disabled:opacity-40 disabled:hover:bg-transparent dark:text-slate-300 dark:hover:bg-slate-800"
                                            >
                                                <ChevronRight className="h-4 w-4" />
                                            </button>
                                        </nav>
                                    )}
                                </div>
                            </div>
                        </>
                    )}
                </div>
            )}

            {exportOpen && selectedStoreData && (
                <ExportModal
                    store={selectedStoreData}
                    // Bot filters (buying / tracking / upload) are only on this page: the Excel has marketplace statuses, or the
                    // four of a US store.
                    statusOptions={fourStatuses
                        ? [{ value: 'all', label: 'All statuses' }, ...US_FILTER_OPTIONS.map(([value, f]) => ({ value: value.slice(3), label: f.label }))]
                        : statusFilterOptions.filter((o) => !BOT_FILTERS[o.value]).map(({ value, label }) => ({ value, label }))}
                    initialStatus={fourStatuses
                        ? (US_FILTERS[statusFilter] ? statusFilter.slice(3) : 'all')
                        : (BOT_FILTERS[statusFilter] ? 'all' : statusFilter)}
                    onExport={(choice) => exportOrdersExcel(selectedStore, selectedStoreData.name || '', choice)}
                    onDone={(scope) => {
                        setExportOpen(false);
                        setMessage({ text: `Excel downloaded (${scope}).`, variant: 'success' });
                    }}
                    onClose={() => setExportOpen(false)}
                />
            )}
            <UploadTrackingModal
                open={uploadAllOpen}
                storeId={selectedStore}
                orderIds={vendorFiltered ? filteredOrders.map((o) => o.id) : null}
                worker={uploadsByFetchLaptop ? 'fetch laptop' : 'Tracking Bot'}
                trackingOnline={uploadsByFetchLaptop ? (bots?.fetch ? !!bots.fetch.online : null) : bots?.tracking ? !!bots.tracking.online : null}
                onClose={() => setUploadAllOpen(false)}
                onQueued={(msg) => {
                    setUploadAllOpen(false);
                    setMessage({ text: msg, variant: 'success' });
                    const store = selectedStore;
                    getOrders(store).then((r) => {
                        if (isCurrentStore(store) && Array.isArray(r.data?.orders)) setOrders(r.data.orders);
                    }).catch(() => {});
                }}
            />
            <ItemIdModal
                order={itemIdOrder}
                lines={itemIdLines(itemIdOrder, storeVendors)}
                loading={savingItemIds}
                error={itemIdError}
                onClose={() => setItemIdOrderId(null)}
                onSubmit={submitItemIds}
            />
            <ReplaceTrackingModal
                open={!!trackingEdit}
                order={trackingEdit?.order}
                tracking={trackingEdit?.tracking}
                loading={savingTracking}
                usCarriers={isUsStore}
                uploadTo={selectedStoreData?.marketplace_name || ''}
                onClose={() => setTrackingEdit(null)}
                onSubmit={submitTracking}
            />
            <ShippingModal
                open={!!shippingOrder}
                order={shippingOrder}
                storeId={selectedStore}
                marketplaceCode={selectedStoreData?.marketplace_code || ''}
                onClose={() => setShippingOrder(null)}
                onSubmit={handleSubmitShipping}
                loading={shippingLoading}
            />
            <CancelOrderModal
                open={!!cancelOrderRow}
                order={cancelOrderRow}
                storeId={selectedStore}
                onClose={() => setCancelOrderRow(null)}
                onSubmit={handleCancelOrder}
                loading={cancelLoading}
            />
            <PartialRefundModal
                open={!!refundOrderRow}
                order={refundOrderRow}
                storeId={selectedStore}
                marketplaceCode={marketplaceCode}
                onClose={() => setRefundOrderRow(null)}
                onSubmit={handlePartialRefund}
                loading={refundLoading}
            />
        </div>
    );
}
