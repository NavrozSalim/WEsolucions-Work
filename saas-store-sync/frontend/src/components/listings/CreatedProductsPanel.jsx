import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { FileDown, Pencil, RefreshCw, Send, Trash2 } from 'lucide-react';
import Button from '../ui/Button';
import {
    deleteListing,
    downloadBunningsErrorReport,
    getCreatedListings,
    getListingPublishProgress,
    persistListingPublishJob,
    publishListings,
    readListingPublishJob,
} from '../../services/listingService';
import BunningsErrorReport, { bunningsErrorsFromListing } from './BunningsErrorReport';
import ListingFormModal from './ListingFormModal';

const STATUS_STYLES = {
    ready: 'bg-sky-50 dark:bg-sky-900/30 text-sky-700 dark:text-sky-300',
    validation_failed: 'bg-amber-50 dark:bg-amber-900/30 text-amber-700 dark:text-amber-300',
    failed: 'bg-rose-50 dark:bg-rose-900/30 text-rose-700 dark:text-rose-300',
    draft: 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300',
};

const STATUS_LABELS = {
    ready: 'Create',
    validation_failed: 'Error',
    failed: 'Push failed',
    draft: 'Draft',
};

const ACTION_LABELS = {
    create: 'Create',
    mapped: 'Mapped',
};

function listingErrorText(listing) {
    const errs = Array.isArray(listing?.validation_errors_json)
        ? listing.validation_errors_json.filter((x) => typeof x === 'string' && x.trim())
        : [];
    if (errs.length) return errs.join(' ');
    const resp = listing?.marketplace_response_json;
    if (resp && typeof resp === 'object') {
        if (typeof resp.error === 'string' && resp.error.trim()) return resp.error.trim();
        if (typeof resp.message === 'string' && resp.message.trim()) return resp.message.trim();
    }
    return '';
}

const PAGE_SIZE = 10;

const FILTER_OPTIONS = [
    { id: 'all', label: 'All' },
    { id: 'ready', label: 'Create status' },
    { id: 'errors', label: 'Errors' },
];

const MARKETPLACE_LABELS = {
    mydeal: 'MyDeal',
    bunnings: 'Bunnings',
    lasoo: 'Lasoo',
    reverb: 'Reverb',
    etsy: 'Etsy',
    temu: 'Temu',
    shopify: 'Shopify',
};

/** Staging queue: new/mapped listings before or after publish attempt. */
export default function CreatedProductsPanel({ storeId, marketplaceCode = '', reloadNonce = 0, onMessage }) {
    const marketplaceKey = String(marketplaceCode || '').trim().toLowerCase();
    const marketplaceLabel = MARKETPLACE_LABELS[marketplaceKey] || String(marketplaceCode || '').trim() || 'the marketplace';
    const [listings, setListings] = useState([]);
    const [totalCount, setTotalCount] = useState(0);
    const [publishableCount, setPublishableCount] = useState(0);
    const [page, setPage] = useState(1);
    const [loading, setLoading] = useState(false);
    const [publishing, setPublishing] = useState(false);
    const [publishQueued, setPublishQueued] = useState(0);
    const [publishProcessed, setPublishProcessed] = useState(0);
    const [editListing, setEditListing] = useState(null);
    const [editOpen, setEditOpen] = useState(false);
    const [filter, setFilter] = useState('all');
    const publishWasActiveRef = useRef(false);
    const publishStartingRef = useRef(false);
    const catalogWaitStarted = useRef(0);
    const loadRef = useRef(() => {});
    const onMessageRef = useRef(onMessage);
    onMessageRef.current = onMessage;

    useEffect(() => {
        setPage(1);
    }, [filter, storeId]);

    const load = useCallback(() => {
        if (!storeId) return;
        setLoading(true);
        getCreatedListings(storeId, {
            page,
            pageSize: PAGE_SIZE,
            status: filter === 'ready' ? 'ready' : undefined,
            errors: filter === 'errors',
        })
            .then((res) => {
                setListings(Array.isArray(res.data) ? res.data : []);
                setTotalCount(Number.isFinite(res.count) ? res.count : 0);
                if (Number.isFinite(res.publishableCount)) {
                    setPublishableCount(res.publishableCount);
                } else {
                    setPublishableCount(
                        (Array.isArray(res.data) ? res.data : []).filter(
                            (l) => l.status === 'ready' || l.status === 'failed',
                        ).length,
                    );
                }
                if (res.publishJob?.active) {
                    setPublishing(true);
                    setPublishQueued(Number(res.publishJob.queued) || 0);
                    setPublishProcessed(Number(res.publishJob.processed) || 0);
                    if (res.publishJob.job_id) persistListingPublishJob(storeId, res.publishJob.job_id);
                }
                if (res.page > res.totalPages && res.totalPages >= 1) {
                    setPage(res.totalPages);
                }
            })
            .catch((err) => {
                if (err.response?.status === 404 && page > 1) {
                    setPage(1);
                    return;
                }
                onMessage?.('Failed to load created products.', 'error');
            })
            .finally(() => setLoading(false));
    }, [storeId, page, filter, onMessage]);

    useEffect(() => {
        load();
    }, [load, reloadNonce]);

    useEffect(() => {
        loadRef.current = load;
    }, [load]);

    useEffect(() => {
        const waiting = marketplaceKey === 'bunnings' && listings.some(
            (row) => row.status === 'ready' && row.marketplace_response_json?.waiting_for_product,
        );
        if (!waiting) {
            catalogWaitStarted.current = 0;
            return undefined;
        }
        if (!catalogWaitStarted.current) catalogWaitStarted.current = Date.now();
        const id = setInterval(() => {
            if (Date.now() - catalogWaitStarted.current > 120000) return;
            loadRef.current();
        }, 8000);
        return () => clearInterval(id);
    }, [listings, marketplaceKey]);

    useEffect(() => {
        if (storeId && readListingPublishJob(storeId)) {
            setPublishing(true);
        }
    }, [storeId]);

    // Poll server publish progress so the banner survives reload and tab switches.
    useEffect(() => {
        if (!storeId) return undefined;
        let cancelled = false;
        let refreshTick = 0;
        publishWasActiveRef.current = false;
        const tick = () => {
            getListingPublishProgress(storeId)
                .then((res) => {
                    if (cancelled) return;
                    const data = res.data || {};
                    const active = Boolean(data.active);
                    if (publishStartingRef.current && !active) return;
                    if (publishStartingRef.current && active) publishStartingRef.current = false;
                    if (active && data.job_id) persistListingPublishJob(storeId, data.job_id);
                    const wasActive = publishWasActiveRef.current;
                    if (wasActive && !active) {
                        persistListingPublishJob(storeId, '');
                        const result = data.result && typeof data.result === 'object' ? data.result : {};
                        const ok = result.ok !== false && !data.error;
                        const msg = data.message
                            || result.message
                            || data.error
                            || (ok ? 'Published to marketplace.' : 'Publish failed.');
                        onMessageRef.current?.(msg, ok ? 'success' : 'error');
                        setPublishing(false);
                        setPublishQueued(0);
                        setPublishProcessed(0);
                        loadRef.current();
                    } else if (!active) {
                        persistListingPublishJob(storeId, '');
                        setPublishing(false);
                        setPublishQueued(0);
                        setPublishProcessed(0);
                    }
                    publishWasActiveRef.current = active;
                    if (active) {
                        setPublishing(true);
                        setPublishQueued(Number(data.queued) || 0);
                        setPublishProcessed(Number(data.processed) || 0);
                        refreshTick += 1;
                        if (refreshTick % 3 === 0) loadRef.current();
                    }
                })
                .catch(() => {
                    if (cancelled) return;
                    if (!readListingPublishJob(storeId) && !publishStartingRef.current) return;
                });
        };
        tick();
        const id = setInterval(tick, 3500);
        return () => {
            cancelled = true;
            clearInterval(id);
        };
    }, [storeId]);

    const handlePublish = (ids = null) => {
        setPublishing(true);
        publishStartingRef.current = true;
        publishListings(storeId, ids)
            .then((res) => {
                if (res.data?.job_id || res.data?.async) {
                    setPublishQueued(Number(res.data?.queued) || 0);
                    setPublishProcessed(0);
                    return;
                }
                publishStartingRef.current = false;
                onMessage?.(res.data?.message || 'Published to marketplace.', 'success');
                setPublishing(false);
                load();
            })
            .catch((err) => {
                publishStartingRef.current = false;
                onMessage?.(err.response?.data?.detail || err.response?.data?.message || 'Publish failed.', 'error');
                setPublishing(false);
                load();
            });
    };

    const handleDownloadErrors = (listingId = '') => {
        downloadBunningsErrorReport(storeId, listingId).catch((err) => {
            onMessage?.(err.message || 'Could not download the Bunnings error report.', 'error');
        });
    };

    const handleDelete = (listing) => {
        if (!window.confirm(`Delete "${listing.external_variant_key}" from this app and the marketplace?`)) return;
        deleteListing(storeId, listing.id)
            .then(() => {
                onMessage?.(`Deleted "${listing.external_variant_key}".`, 'success');
                load();
            })
            .catch((err) => {
                const d = err.response?.data?.detail;
                const msg = typeof d === 'string' && d.trim()
                    ? d
                    : (Array.isArray(d) ? d.filter(Boolean).join(' ') : '') || 'Delete failed.';
                onMessage?.(msg, 'error');
            });
    };

    const showBunningsErrorReport = marketplaceKey === 'bunnings' && listings.some((l) => l.status === 'failed');
    const totalPages = Math.max(1, Math.ceil(totalCount / PAGE_SIZE) || 1);
    const safePage = Math.min(Math.max(1, page), totalPages);
    const rangeStart = totalCount === 0 ? 0 : (safePage - 1) * PAGE_SIZE + 1;
    const rangeEnd = Math.min(safePage * PAGE_SIZE, totalCount);

    return (
        <div className="overflow-hidden rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-700 px-4 py-3">
                <div>
                    <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Created products</h2>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                        Listings from Create or Bulk upload. Fix errors, then publish to move them to Inventory management.
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-600 p-0.5">
                        {FILTER_OPTIONS.map((opt) => (
                            <button
                                key={opt.id}
                                type="button"
                                onClick={() => setFilter(opt.id)}
                                className={`rounded-md px-2.5 py-1 text-xs font-semibold transition ${
                                    filter === opt.id
                                        ? 'bg-accent-500 text-white'
                                        : 'text-slate-600 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'
                                }`}
                            >
                                {opt.label}
                            </button>
                        ))}
                    </div>
                    {showBunningsErrorReport && (
                        <Button variant="secondary" size="sm" onClick={() => handleDownloadErrors('')}>
                            <FileDown className="mr-1.5 h-4 w-4" />
                            Error report
                        </Button>
                    )}
                    <Button variant="secondary" size="sm" onClick={load} disabled={loading}>
                        <RefreshCw className={`mr-1.5 h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
                        Refresh
                    </Button>
                    <Button
                        variant="primary"
                        size="sm"
                        onClick={() => handlePublish(null)}
                        disabled={publishing || publishableCount === 0}
                    >
                        <Send className="mr-1.5 h-4 w-4" />
                        {publishing ? 'Publishing…' : `Publish all (${publishableCount})`}
                    </Button>
                </div>
            </div>
            {publishing && (
                <div className="flex items-center gap-2 border-b border-sky-200 bg-sky-50 px-4 py-2.5 text-sm text-sky-800 dark:border-sky-800 dark:bg-sky-950/40 dark:text-sky-200">
                    <RefreshCw className="h-4 w-4 shrink-0 animate-spin" />
                    {publishQueued > 0
                        ? `Creating ${Math.min(publishProcessed, publishQueued).toLocaleString()} / ${publishQueued.toLocaleString()} product${publishQueued === 1 ? '' : 's'} on ${marketplaceLabel}.`
                        : `Creating products on ${marketplaceLabel}.`}
                    {' '}This can take several minutes. You can leave this page — the banner will still be here when you come back.
                </div>
            )}

            <div className="overflow-x-auto">
                {loading && listings.length === 0 ? (
                    <p className="px-4 py-6 text-sm text-slate-500 dark:text-slate-400">Loading created products…</p>
                ) : listings.length === 0 ? (
                    <p className="px-4 py-6 text-sm text-slate-500 dark:text-slate-400">
                        No created products yet. Use “Create Listing” or “Bulk Listing” in the toolbar above.
                    </p>
                ) : (
                    <table className="w-full text-left text-sm">
                        <thead className="bg-slate-50 dark:bg-slate-800 text-xs uppercase text-slate-500 dark:text-slate-400">
                            <tr>
                                <th className="px-4 py-2.5">SKU / Variant</th>
                                <th className="px-4 py-2.5">Title</th>
                                <th className="px-4 py-2.5">Action</th>
                                <th className="px-4 py-2.5">Price</th>
                                <th className="px-4 py-2.5">Stock</th>
                                <th className="px-4 py-2.5">Status</th>
                                <th className="px-4 py-2.5 text-right">Actions</th>
                            </tr>
                        </thead>
                        <tbody>
                            {listings.map((l) => {
                                const bunningsErrors = marketplaceKey === 'bunnings' ? bunningsErrorsFromListing(l) : [];
                                const errorText = bunningsErrors.length ? '' : listingErrorText(l);
                                const waitingForReview = l.status === 'ready'
                                    && Boolean(l.marketplace_response_json?.waiting_for_product);
                                const showError = Boolean(errorText) && (
                                    l.status === 'failed'
                                    || l.status === 'validation_failed'
                                    || l.status === 'ready'
                                );
                                const invalidData = marketplaceKey === 'bunnings'
                                    && l.marketplace_response_json?.catalog_status === 'invalid';
                                const statusLabel = marketplaceKey === 'bunnings' && l.status === 'failed'
                                    ? (invalidData ? 'Invalid data' : 'Not created')
                                    : (STATUS_LABELS[l.status] || l.status);
                                return (
                                <Fragment key={l.id}>
                                <tr className="border-t border-slate-100 dark:border-slate-800">
                                    <td className="px-4 py-2.5">
                                        <p className="font-medium text-slate-900 dark:text-slate-100">{l.sku || l.external_variant_key}</p>
                                    </td>
                                    <td className="max-w-[240px] truncate px-4 py-2.5 text-slate-700 dark:text-slate-300" title={l.title}>
                                        {l.title || '—'}
                                    </td>
                                    <td className="px-4 py-2.5 text-slate-600 dark:text-slate-400">
                                        {ACTION_LABELS[l.action] || l.action}
                                    </td>
                                    <td className="px-4 py-2.5 text-slate-700 dark:text-slate-300">
                                        ${Number(l.sale_price).toFixed(2)}
                                    </td>
                                    <td className="px-4 py-2.5 text-slate-700 dark:text-slate-300">
                                        {l.infinite_quantity ? '∞' : l.inventory}
                                    </td>
                                    <td className="px-4 py-2.5">
                                        <span
                                            className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLES[l.status] || STATUS_STYLES.draft}`}
                                            title={errorText || undefined}
                                        >
                                            {statusLabel}
                                        </span>
                                        {showError && (
                                            <p className="mt-1 max-w-[220px] text-xs text-rose-600 dark:text-rose-400" title={errorText}>
                                                {errorText}
                                            </p>
                                        )}
                                        {waitingForReview && !showError && (
                                            <p className="mt-1 max-w-[220px] text-xs text-amber-700 dark:text-amber-300">
                                                Sent. Waiting for Bunnings review.
                                            </p>
                                        )}
                                    </td>
                                    <td className="px-4 py-2.5">
                                        <div className="flex items-center justify-end gap-1">
                                            {(l.status === 'ready' || l.status === 'failed') && (
                                                <button
                                                    type="button"
                                                    title="Publish"
                                                    className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800"
                                                    onClick={() => handlePublish([l.id])}
                                                    disabled={publishing}
                                                >
                                                    <Send className="h-4 w-4" />
                                                </button>
                                            )}
                                            <button
                                                type="button"
                                                title="Edit"
                                                className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800"
                                                onClick={() => { setEditListing(l); setEditOpen(true); }}
                                            >
                                                <Pencil className="h-4 w-4" />
                                            </button>
                                            <button
                                                type="button"
                                                title="Delete"
                                                className="rounded-md p-1.5 text-rose-500 hover:bg-rose-50 dark:hover:bg-rose-900/20"
                                                onClick={() => handleDelete(l)}
                                            >
                                                <Trash2 className="h-4 w-4" />
                                            </button>
                                        </div>
                                    </td>
                                </tr>
                                {bunningsErrors.length > 0 && (
                                    <tr className="bg-rose-50/40 dark:bg-rose-950/20">
                                        <td colSpan={7} className="px-4 pb-3">
                                            <BunningsErrorReport
                                                errors={bunningsErrors}
                                                heading={invalidData ? 'Invalid data on Bunnings' : 'Not created on Bunnings'}
                                                onDownload={() => handleDownloadErrors(l.id)}
                                            />
                                        </td>
                                    </tr>
                                )}
                                </Fragment>
                                );
                            })}
                        </tbody>
                    </table>
                )}
            </div>

            {totalCount > PAGE_SIZE && (
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 dark:border-slate-700 px-4 py-3">
                    <p className="text-sm text-slate-500 dark:text-slate-400">
                        Showing{' '}
                        <span className="font-medium text-slate-700 dark:text-slate-300">{rangeStart}</span>
                        –
                        <span className="font-medium text-slate-700 dark:text-slate-300">{rangeEnd}</span>
                        {' '}of{' '}
                        <span className="font-medium text-slate-700 dark:text-slate-300">{totalCount.toLocaleString()}</span>
                        {' '}listings
                    </p>
                    <div className="flex items-center gap-1">
                        <button
                            type="button"
                            onClick={() => setPage((p) => Math.max(1, p - 1))}
                            disabled={safePage <= 1 || loading}
                            className="rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700 transition disabled:opacity-40 disabled:cursor-not-allowed"
                        >
                            Previous
                        </button>
                        {Array.from({ length: totalPages }, (_, i) => i + 1)
                            .filter((pg) => pg === 1 || pg === totalPages || Math.abs(pg - safePage) <= 1)
                            .reduce((acc, pg, idx, arr) => {
                                if (idx > 0 && pg - arr[idx - 1] > 1) acc.push('...');
                                acc.push(pg);
                                return acc;
                            }, [])
                            .map((pg, i) =>
                                pg === '...' ? (
                                    <span key={`dot-${i}`} className="px-1 text-slate-400">…</span>
                                ) : (
                                    <button
                                        key={pg}
                                        type="button"
                                        onClick={() => setPage(pg)}
                                        disabled={loading}
                                        className={`rounded-md px-3 py-1.5 text-sm font-medium transition ${
                                            pg === safePage
                                                ? 'bg-accent-600 text-white dark:bg-accent-500'
                                                : 'border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700'
                                        } disabled:opacity-40 disabled:cursor-not-allowed`}
                                    >
                                        {pg}
                                    </button>
                                )
                            )}
                        <button
                            type="button"
                            onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                            disabled={safePage >= totalPages || loading}
                            className="rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700 transition disabled:opacity-40 disabled:cursor-not-allowed"
                        >
                            Next
                        </button>
                    </div>
                </div>
            )}

            <ListingFormModal
                open={editOpen}
                onClose={() => setEditOpen(false)}
                onSaved={() => load()}
                storeId={storeId}
                marketplaceCode={marketplaceCode}
                listing={editListing}
            />
        </div>
    );
}
