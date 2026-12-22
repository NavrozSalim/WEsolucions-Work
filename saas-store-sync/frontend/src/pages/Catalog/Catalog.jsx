import { useState, useEffect, useRef, useCallback, useLayoutEffect } from 'react';
import { createPortal } from 'react-dom';
import { Link, useSearchParams } from 'react-router-dom';
import {
    Bot,
    Search,
    UploadCloud,
    Send,
    RefreshCw,
    Trash2,
    ChevronLeft,
    ChevronDown,
    Store,
    ExternalLink,
    Settings,
    Package,
    RotateCcw,
    FileText,
    Download,
    MoreVertical,
    AlertTriangle,
    FileDown,
    ScrollText,
    Plus,
    Layers,
    SearchCheck,
    CircleOff,
} from 'lucide-react';
import { getMarketplaces, deleteStore } from '../../services/storeService';
import {
    getCatalogStores,
    getProducts,
    getCatalogUploads,
    uploadCatalog,
    triggerCatalogSync,
    triggerCatalogScrape,
    downloadSampleTemplate,
    resolveMarketplaceTemplateKind,
    resetProductSyncStatus,
    deleteCatalogUpload,
    downloadCatalogUploadErrors,
    downloadCatalogUploadFile,
    exportCatalogProducts,
    triggerCatalogPushListings,
    triggerCatalogCriticalZero,
    triggerCatalogFailedZero,
    resetCatalogListingsPending,
    getCatalogActivityLogs,
    getScrapeProgress,
    getPushListingsProgress,
    cancelCatalogScrape,
    cancelCatalogPushListings,
    updateProductMapping,
    downloadMydealTemplates,
    getMydealTemplateStatus,
} from '../../services/catalogService';
import MydealUploadModal from '../../components/catalog/MydealUploadModal';
import SendToAutoBotModal from '../../components/catalog/SendToAutoBotModal';
import TemporaryOfsModal from '../../components/catalog/TemporaryOfsModal';
import MydealMarketplaceUploadModal from '../../components/catalog/MydealMarketplaceUploadModal';
import ListingFormModal from '../../components/listings/ListingFormModal';
import VendorFileButton from '../../components/catalog/VendorFileButton';
import { formatNumber, vendorName } from '../../utils/format';
import BulkListingModal from '../../components/listings/BulkListingModal';
import MarketplaceLookupModal from '../../components/listings/MarketplaceLookupModal';
import CreatedProductsPanel from '../../components/listings/CreatedProductsPanel';
import InventoryManagementPanel from '../../components/listings/InventoryManagementPanel';
import Button from '../../components/ui/Button';
import Select from '../../components/ui/Select';
import ConfirmModal from '../../components/ui/ConfirmModal';
import PageHeader from '../../components/design/PageHeader';
import EmptyState from '../../components/design/EmptyState';
import Badge from '../../components/design/Badge';
import UpdateWithFileModal from '../../components/catalog/UpdateWithFileModal';
import VendorScopeMenu from '../../components/catalog/VendorScopeMenu';
import {
    CRITICAL_ACTION_OPTIONS,
    RESET_PENDING_OPTIONS,
    CriticalActionDropdown,
    ResetPendingDropdown,
} from '../../components/catalog/InventoryActionMenus';
import { getListingUploads, downloadListingUploadErrors, exportListingUpload, deleteListingUpload } from '../../services/listingService';
import { useSidebarActivity } from '../../context/SidebarActivityContext';
import { placeFixedMenu } from '../../utils/fixedMenuPosition';
import ThemedSelect from '../../components/ui/ThemedSelect';

const syncStatusVariant = {
    synced: 'success',
    scraped: 'warning',
    needs_attention: 'error',
    pending: 'warning',
    failed: 'error',
};
const syncStatusLabel = {
    synced: 'Synced',
    scraped: 'Scrape',
    needs_attention: 'Needs attention',
    pending: 'Pending',
    failed: 'Failed',
};
const uploadStatusVariant = {
    synced: 'success', validated: 'success', pending: 'warning',
    processing: 'warning', fetching: 'warning', partial: 'error', failed: 'error',
    completed: 'success',
};
const uploadStatusLabel = {
    synced: 'Success', validated: 'Success', pending: 'Pending',
    ingesting: 'Ingesting',
    processing: 'Processing', partial: 'Partial', failed: 'Failed',
    completed: 'Success',
};

function catalogFileReadyMessage(upload) {
    const n = Number(upload?.total_rows) || 0;
    return `File processed${n ? ` (${n.toLocaleString()} row${n === 1 ? '' : 's'})` : ''}. `
        + 'Use Ready to Upload to create products.';
}
/** Managed-store Upload history status badge text. */
function managedUploadStatusText(u) {
    if (u.status === 'pending' || u.status === 'processing') {
        const done = Number(u.processed_rows) || 0;
        const total = Number(u.total_rows) || 0;
        if (total > 0 && done > 0) return `Creating (${done}/${total})`;
        return 'Creating';
    }
    if (u.status === 'fetching') return 'Fetching status from Bunnings';
    if (u.status === 'completed' && /on Bunnings/i.test(u.message || '')) return 'Created on Bunnings';
    const bunningsErrors = (u.status === 'partial' || u.status === 'failed')
        && /Bunnings/i.test(u.message || '')
        && Number(u.error_rows) > 0
        && Number(u.total_rows) > 0;
    if (bunningsErrors) return `${u.error_rows} of ${u.total_rows} in error`;
    if (u.status === 'partial' || u.status === 'failed') return 'Error';
    if (u.action === 'delete_system') return 'Deleted from system';
    if (u.action === 'delete') return 'Deleted';
    if (u.action === 'mapped') return 'Mapped';
    return 'Created';
}

function formatListingLogActionType(upload) {
    const name = (upload.filename || '').trim();
    if (name.startsWith('Edit ')) return 'edit';
    if (name === 'Publish to marketplace') return 'publish';
    if (name === 'Push inventory to marketplace') return 'push inventory';
    return (upload.action || 'event').replace(/_/g, ' ');
}

/** Merge scrape/sync CatalogActivityLog rows with listing Edit/Publish/Push uploads. */
function mergeActivityLogs(catalogLogs, listingUploads) {
    const fromUploads = (listingUploads || []).map((u) => ({
        id: `listing-upload-${u.id}`,
        created_at: u.created_at,
        action_type: formatListingLogActionType(u),
        message: u.message || u.filename || 'Listing activity',
        user_email: u.user_name || '',
    }));
    return [...(catalogLogs || []), ...fromUploads].sort(
        (a, b) => new Date(b.created_at || 0) - new Date(a.created_at || 0),
    );
}

function formatDate(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/** Short, user-friendly "~12 min" / "~45 sec" / "~1 h 5 min" from seconds. */
function formatEtaShort(seconds) {
    if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return null;
    const s = Math.round(seconds);
    if (s < 60) return `~${s} sec`;
    if (s < 3600) return `~${Math.round(s / 60)} min`;
    const h = Math.floor(s / 3600);
    const m = Math.round((s - h * 3600) / 60);
    return m === 0 ? `~${h} h` : `~${h} h ${m} min`;
}

/** Prefer server detail for errors; keep wording plain for non-technical users. */
function isMydealMarketplace(storeData) {
    const code = (storeData?.marketplace_code || storeData?.marketplace_name || '')
        .toString()
        .trim()
        .toLowerCase();
    return code === 'mydeal';
}

function formatCatalogError(err) {
    if (err?.isDownloadError && err.message) return err.message;
    const status = err.response?.status;
    const d = err.response?.data;
    if (typeof Blob !== 'undefined' && d instanceof Blob) {
        return err.message || 'Download failed.';
    }
    const looksLikeHtml = (value) => (
        typeof value === 'string' && (value.includes('<html') || value.includes('<!doctype'))
    );
    if (status === 429) {
        if (typeof d === 'string' && d.trim() && !looksLikeHtml(d)) return d;
        if (typeof d?.detail === 'string' && d.detail.trim() && !looksLikeHtml(d.detail)) return d.detail;
        return 'Too many requests — wait a minute, then refresh the page. Sync may still be running on the server.';
    }
    if (typeof d === 'string' && d.trim() && !looksLikeHtml(d)) return d;
    if (d?.detail != null) {
        if (typeof d.detail === 'string') {
            return looksLikeHtml(d.detail)
                ? 'Something went wrong on our side. Please try again in a moment.'
                : d.detail;
        }
        if (Array.isArray(d.detail)) return d.detail.map((x) => x?.msg || x).filter(Boolean).join('; ') || 'Something went wrong. Please try again.';
        return String(d.detail);
    }
    if (d?.error && typeof d.error === 'string') return d.error;
    if (d?.message && typeof d.message === 'string') return d.message;
    if (status === 500) return 'Something went wrong on our side. Please try again in a moment.';
    if (err.code === 'ECONNABORTED') return 'The request took too long. Check your connection and try again.';
    return err.message || 'Something went wrong. Please try again.';
}

function UploadActionsDropdown({ upload, storeId, syncing, scraping, syncingUploadId, scrapingUploadId, deletingUploadId, onSync, onScrape, onDelete, onDownload, onDownloadErrors, onError }) {
    const [open, setOpen] = useState(false);
    const [menuPos, setMenuPos] = useState({ top: 0, right: 0 });
    const triggerRef = useRef(null);
    const menuRef = useRef(null);

    const updatePosition = useCallback(() => {
        setMenuPos(placeFixedMenu(triggerRef.current, menuRef.current, { align: 'right' }));
    }, []);

    useLayoutEffect(() => {
        if (!open) return;
        updatePosition();
        const id = requestAnimationFrame(() => updatePosition());
        const onScroll = () => updatePosition();
        window.addEventListener('scroll', onScroll, true);
        window.addEventListener('resize', onScroll);
        return () => {
            cancelAnimationFrame(id);
            window.removeEventListener('scroll', onScroll, true);
            window.removeEventListener('resize', onScroll);
        };
    }, [open, updatePosition]);

    useEffect(() => {
        if (!open) return;
        const handler = (e) => {
            if (triggerRef.current?.contains(e.target) || menuRef.current?.contains(e.target)) return;
            setOpen(false);
        };
        document.addEventListener('mousedown', handler);
        return () => document.removeEventListener('mousedown', handler);
    }, [open]);

    const u = upload;
    const items = [];

    if (['pending', 'validated'].includes(u.status)) {
        items.push({
            label: 'Sync catalog',
            icon: <RefreshCw className={`h-4 w-4 shrink-0 ${syncing && syncingUploadId === u.id ? 'animate-spin' : ''}`} />,
            onClick: () => onSync(u.id),
            disabled: syncing,
            className: 'text-accent-700 dark:text-accent-400',
        });
    }
    if (u.status === 'synced' || u.status === 'partial') {
        items.push({
            label: 'Scrape',
            icon: <RefreshCw className={`h-4 w-4 shrink-0 ${scraping && scrapingUploadId === u.id ? 'animate-spin' : ''}`} />,
            onClick: () => onScrape(u.id),
            disabled: scraping,
            className: 'text-slate-700 dark:text-slate-300',
        });
    }
    items.push({
        label: 'Download File',
        icon: <Download className="h-4 w-4 shrink-0" />,
        onClick: () => onDownload(storeId, u.id, u.original_filename),
        className: 'text-slate-700 dark:text-slate-300',
    });
    if (u.has_errors) {
        items.push({
            label: u.error_row_count ? `Download Errors (${u.error_row_count})` : 'Download Errors',
            icon: <AlertTriangle className="h-4 w-4 shrink-0" />,
            onClick: () => onDownloadErrors(storeId, u.id),
            className: 'text-amber-600 dark:text-amber-400',
        });
    }
    items.push({ divider: true });
    items.push({
        label: 'Delete',
        icon: <Trash2 className="h-4 w-4 shrink-0" />,
        onClick: () => onDelete(u),
        disabled: deletingUploadId === u.id,
        className: 'text-rose-600 dark:text-rose-400',
    });

    const menu = open && createPortal(
        <div
            ref={menuRef}
            role="menu"
            style={{ position: 'fixed', top: menuPos.top, right: menuPos.right, zIndex: 99999 }}
            className="min-w-56 rounded-xl border border-slate-200 bg-white p-1.5 shadow-dropdown dark:border-slate-700 dark:bg-slate-800 overflow-visible"
        >
            {items.map((item, i) =>
                item.divider ? (
                    <div key={i} className="my-1 border-t border-slate-100 dark:border-slate-700" role="separator" />
                ) : (
                    <button
                        key={i}
                        type="button"
                        role="menuitem"
                        disabled={item.disabled}
                        onClick={() => { setOpen(false); item.onClick(); }}
                        className={`flex w-full items-center gap-3 whitespace-nowrap rounded-lg px-3 py-2 text-left text-sm transition-colors hover:bg-slate-100 dark:hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40 ${item.className}`}
                    >
                        {item.icon}
                        <span>{item.label}</span>
                    </button>
                )
            )}
        </div>,
        document.body,
    );

    return (
        <>
            <button
                ref={triggerRef}
                type="button"
                aria-haspopup="menu"
                aria-expanded={open}
                onClick={() => {
                    setOpen((o) => {
                        if (!o) setMenuPos(placeFixedMenu(triggerRef.current, null, { align: 'right' }));
                        return !o;
                    });
                }}
                className="inline-flex size-8 items-center justify-center rounded-lg text-slate-500 ring-offset-2 ring-offset-white transition hover:bg-slate-100 hover:text-slate-800 focus:outline-hidden focus:ring-2 focus:ring-accent-500 dark:text-slate-400 dark:ring-offset-slate-900 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                title="Actions"
            >
                <MoreVertical className="h-4 w-4" />
            </button>
            {menu}
        </>
    );
}

function ManagedUploadActionsDropdown({
    upload,
    storeId,
    deletingId,
    onExport,
    onDownloadErrors,
    onDelete,
}) {
    const [open, setOpen] = useState(false);
    const [menuPos, setMenuPos] = useState({ top: 0, right: 0 });
    const triggerRef = useRef(null);
    const menuRef = useRef(null);

    const updatePosition = useCallback(() => {
        setMenuPos(placeFixedMenu(triggerRef.current, menuRef.current, { align: 'right' }));
    }, []);

    useLayoutEffect(() => {
        if (!open) return;
        updatePosition();
        const id = requestAnimationFrame(() => updatePosition());
        const onScroll = () => updatePosition();
        window.addEventListener('scroll', onScroll, true);
        window.addEventListener('resize', onScroll);
        return () => {
            cancelAnimationFrame(id);
            window.removeEventListener('scroll', onScroll, true);
            window.removeEventListener('resize', onScroll);
        };
    }, [open, updatePosition]);

    useEffect(() => {
        if (!open) return;
        const handler = (e) => {
            if (triggerRef.current?.contains(e.target) || menuRef.current?.contains(e.target)) return;
            setOpen(false);
        };
        document.addEventListener('mousedown', handler);
        return () => document.removeEventListener('mousedown', handler);
    }, [open]);

    const u = upload;
    const inflight = u.status === 'pending' || u.status === 'processing' || u.status === 'fetching';
    const hasErrors = !inflight && ((u.error_rows ?? 0) > 0 || u.status === 'failed' || u.status === 'partial');
    const busy = deletingId === u.id;
    const items = [];
    if (!inflight) {
        items.push({
            label: 'Export',
            icon: <FileDown className="h-4 w-4 shrink-0" />,
            onClick: () => onExport(storeId, u.id, u.filename),
            className: 'text-slate-700 dark:text-slate-300',
        });
    }
    if (hasErrors) {
        items.push({
            label: u.error_rows ? `Download Errors (${u.error_rows})` : 'Download Errors',
            icon: <AlertTriangle className="h-4 w-4 shrink-0" />,
            onClick: () => onDownloadErrors(storeId, u.id, u.filename),
            className: 'text-amber-600 dark:text-amber-400',
        });
    }
    if (items.length) {
        items.push({ divider: true });
    }
    items.push({
        label: 'Delete (app + marketplace)',
        icon: <Trash2 className="h-4 w-4 shrink-0" />,
        onClick: () => onDelete(u),
        disabled: busy || inflight,
        className: 'text-rose-600 dark:text-rose-400',
    });

    const menu = open && createPortal(
        <div
            ref={menuRef}
            role="menu"
            style={{ position: 'fixed', top: menuPos.top, right: menuPos.right, zIndex: 99999 }}
            className="min-w-60 rounded-xl border border-slate-200 bg-white p-1.5 shadow-dropdown dark:border-slate-700 dark:bg-slate-800 overflow-visible"
        >
            {items.map((item, i) =>
                item.divider ? (
                    <div key={i} className="my-1 border-t border-slate-100 dark:border-slate-700" role="separator" />
                ) : (
                    <button
                        key={i}
                        type="button"
                        role="menuitem"
                        disabled={item.disabled}
                        onClick={() => { setOpen(false); item.onClick(); }}
                        className={`flex w-full items-center gap-3 whitespace-nowrap rounded-lg px-3 py-2 text-left text-sm transition-colors hover:bg-slate-100 dark:hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40 ${item.className}`}
                    >
                        {item.icon}
                        <span>{item.label}</span>
                    </button>
                )
            )}
        </div>,
        document.body,
    );

    return (
        <>
            <button
                ref={triggerRef}
                type="button"
                aria-haspopup="menu"
                aria-expanded={open}
                onClick={() => {
                    setOpen((o) => {
                        if (!o) setMenuPos(placeFixedMenu(triggerRef.current, null, { align: 'right' }));
                        return !o;
                    });
                }}
                className="inline-flex size-8 items-center justify-center rounded-lg text-slate-500 ring-offset-2 ring-offset-white transition hover:bg-slate-100 hover:text-slate-800 focus:outline-hidden focus:ring-2 focus:ring-accent-500 dark:text-slate-400 dark:ring-offset-slate-900 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                title="Actions"
            >
                <MoreVertical className="h-4 w-4" />
            </button>
            {menu}
        </>
    );
}

function formatLastSync(lastSync) {
    if (!lastSync) return '—';
    const d = new Date(lastSync);
    const now = new Date();
    const diff = Math.floor((now - d) / 60000);
    if (diff < 1) return 'Just now';
    if (diff < 60) return `${diff}m ago`;
    const h = Math.floor(diff / 60);
    if (h < 24) return `${h}h ago`;
    return `${Math.floor(h / 24)}d ago`;
}

function formatLastStatus(product) {
    const st = product.sync_status || 'pending';
    if (st === 'synced' && product.last_sync_time) {
        return `Sync · ${formatLastSync(product.last_sync_time)}`;
    }
    if (product.last_scrape_time) {
        return `Scrape · ${formatLastSync(product.last_scrape_time)}`;
    }
    return '—';
}

/** Fallback when API does not send margin_display — show sale÷cost as ×N. */
function calcMargin(vendorPrice, storePrice) {
    if (!vendorPrice || !storePrice || parseFloat(vendorPrice) === 0) return '—';
    const v = parseFloat(vendorPrice);
    const s = parseFloat(storePrice);
    if (!Number.isFinite(v) || !Number.isFinite(s) || v <= 0 || s <= 0) return '—';
    const mult = Math.round((s / v) * 100) / 100;
    return `×${mult}`;
}

function formatMarginCell(product) {
    const md = product.margin_display ?? product.marginDisplay;
    if (md != null && md !== '') {
        return md;
    }
    return calcMargin(product.vendor_price, product.store_price);
}

function formatPrice(val) {
    if (val == null || val === '') return '—';
    const n = parseFloat(val);
    return isNaN(n) ? '—' : `$${n.toFixed(2)}`;
}

/** Compact numeric display for Pack QTY / Prep Fees / Shipping Fees columns.
 *  Uses up to 2 decimal places and strips trailing zeros so "1.0000" shows as
 *  "1" and "0.5000" shows as "0.5". Returns em-dash for null/empty/NaN.
 */
function formatNumericCell(val) {
    if (val == null || val === '') return '—';
    const n = parseFloat(val);
    if (isNaN(n)) return '—';
    return n.toFixed(2).replace(/\.?0+$/, '');
}

/** Inline-editable numeric cell used by the Pack / Prep / Ship columns.
 *  Click the value → turns into an input; Enter or blur submits, Esc cancels.
 *  ``onSave`` is fired with the new numeric value (or ``null`` on empty) and
 *  must return a Promise so we can show a spinner + revert on failure.
 */
function EditableNumericCell({ value, onSave, disabled = false, fieldLabel = 'value' }) {
    const [editing, setEditing] = useState(false);
    const [draft, setDraft] = useState('');
    const [saving, setSaving] = useState(false);
    const inputRef = useRef(null);

    useEffect(() => {
        if (editing && inputRef.current) {
            inputRef.current.focus();
            inputRef.current.select();
        }
    }, [editing]);

    const startEditing = () => {
        if (disabled || saving) return;
        setDraft(value == null ? '' : String(value));
        setEditing(true);
    };

    const commit = async () => {
        const trimmed = draft.trim();
        const parsed = trimmed === '' ? null : Number(trimmed);
        if (trimmed !== '' && (isNaN(parsed) || parsed < 0)) {
            setEditing(false);
            return;
        }
        const current = value == null ? null : Number(value);
        if (current === parsed || (current == null && parsed == null)) {
            setEditing(false);
            return;
        }
        setSaving(true);
        try {
            await onSave(parsed);
            setEditing(false);
        } catch {
            // keep the editor open on failure so the user can fix or cancel
        } finally {
            setSaving(false);
        }
    };

    if (editing) {
        return (
            <input
                ref={inputRef}
                type="number"
                step="0.01"
                min="0"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onBlur={commit}
                onKeyDown={(e) => {
                    if (e.key === 'Enter') commit();
                    else if (e.key === 'Escape') setEditing(false);
                }}
                disabled={saving}
                className="w-20 rounded border border-slate-300 bg-white px-1.5 py-0.5 text-right text-xs font-mono text-slate-900 focus:border-accent-500 focus:outline-hidden focus:ring-1 focus:ring-accent-500 disabled:opacity-60 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                aria-label={`Edit ${fieldLabel}`}
            />
        );
    }

    return (
        <button
            type="button"
            onClick={startEditing}
            disabled={disabled}
            title={disabled ? undefined : `Click to edit ${fieldLabel}`}
            className={`inline-block min-w-12 rounded px-1.5 py-0.5 text-right font-mono text-xs tabular-nums ${
                value == null
                    ? 'text-rose-500 hover:bg-rose-50 dark:hover:bg-rose-900/20'
                    : 'text-slate-700 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800'
            } ${disabled ? 'cursor-not-allowed opacity-60' : 'cursor-text'} ${saving ? 'animate-pulse' : ''}`}
        >
            {formatNumericCell(value)}
        </button>
    );
}

/**
 * Pull a normalized list of per-vendor progress summaries from the server's
 * scrape-progress payload.
 *
 * The backend returns a ``vendors`` dict keyed by code (e.g. ``heb``,
 * ``costco``) with a uniform shape — see ``CatalogScrapeProgressView`` in
 * ``backend/catalog/views.py``. If an older server build is in play we fall
 * back to synthesizing a single HEB entry from the legacy flat ``heb_*``
 * keys so the UI keeps working during rollout.
 */
function getVendorSummaries(progress) {
    if (!progress) return [];
    if (progress.vendors && typeof progress.vendors === 'object') {
        return Object.entries(progress.vendors)
            .filter(([, v]) => v && v.has_products)
            .map(([code, v]) => ({ code, ...v }));
    }
    if (progress.has_heb) {
        return [{
            code: 'heb',
            label: 'HEB',
            has_products: true,
            total: progress.heb_total,
            scraped: progress.heb_scraped,
            pending: progress.heb_pending,
            by_status: progress.heb_by_status,
            pct: progress.heb_pct,
            last_ingest_at: progress.heb_last_ingest_at,
            ingested_last_5m: progress.heb_ingested_last_5m,
            ingested_last_24h: progress.heb_ingested_last_24h,
            job: progress.heb_job,
            queue: progress.heb_queue,
        }];
    }
    return [];
}

/**
 * Rows still waiting for a scrape pass (``sync_status='pending'`` only).
 * ``pending`` on the vendor payload also counts failed/needs_attention for
 * display; use this when deciding whether a scrape is still running.
 */
function vendorSyncPending(vendor) {
    if (!vendor) return 0;
    if (typeof vendor.sync_pending === 'number') return vendor.sync_pending;
    return (vendor.by_status?.pending) || 0;
}

/** True when a desktop/server ingest job is actively running (not merely failed rows). */
function vendorIngestIsRunning(vendor) {
    if (!vendor) return false;
    const job = vendorIngestJob(vendor);
    const jobStatus = job?.status;
    if (jobStatus === 'pending') return true;
    if (jobStatus === 'claimed') {
        const runner = vendor.runner || 'desktop';
        if (runner === 'server') {
            return vendorSyncPending(vendor) > 0;
        }
        return true;
    }
    return false;
}

/**
 * Pick the vendor that should drive the Scrape button label and tracking
 * state when a store has products from multiple desktop-runner vendors.
 * Prefer one that still has pending work; otherwise fall back to the first.
 *
 * ``runner: 'live'`` vendors (e.g. Costco AU with proxies) are scraped on the
 * server and are tracked by ``server_celery_scrape``, not by desktop polling.
 */
/** Feed/desktop progress keys used by the scrape progress payload. */
function progressVendorKey(code) {
    const c = String(code || '').trim().toLowerCase();
    if (c.startsWith('heb')) return 'heb';
    if (c.startsWith('costco')) return 'costco';
    if (c.startsWith('vevor')) return 'vevor';
    if (c.startsWith('costway')) return 'costway';
    return '';
}

function isNonLiveVendor(vendor) {
    return Boolean(vendor && vendor.runner !== 'live');
}

function getActiveVendor(vendors) {
    const nonLive = Array.isArray(vendors) ? vendors.filter(isNonLiveVendor) : [];
    if (nonLive.length === 0) return null;
    return nonLive.find((v) => vendorSyncPending(v) > 0 || vendorIngestIsRunning(v)) || nonLive[0];
}

/** HebScrapeJob desktop queue — not used for ``runner: live`` (Amazon/eBay server scrapes). */
function vendorIngestJob(vendor) {
    if (!vendor || vendor.runner === 'live') return null;
    return vendor.job || null;
}

function vendorIngestQueue(vendor) {
    if (!vendor || vendor.runner === 'live') return null;
    return vendor.queue || null;
}

/**
 * Status strip rendered above the product table for stores with products
 * from a desktop-runner vendor (HEB, Costco, …).
 *
 * Shows, live, whether the desktop runner is uploading prices to this server:
 *   - progress bar with scraped/total
 *   - last ingest upload (relative time)
 *   - 5-min / 24-h ingest counts
 *   - tracking state (so the user knows the Scrape button is intentionally
 *     still working in the background)
 */
function VendorProgressStrip({ vendor, tracking, onStopScrape, stopping, storeId, onFileUploaded }) {
    if (!vendor || !vendor.has_products) return null;
    const label = vendorName(vendor.label || vendor.code) || 'Vendor';
    const runner = vendor.runner || 'live';
    const isFileVendor = runner === 'file' && Boolean(vendor.file);
    const runnerLabel = runner === 'desktop'
        ? 'your computer'
        : runner === 'server'
            ? 'data feed'
            : runner === 'file'
                ? 'vendor file'
                : 'live price check';
    const pct = Math.max(0, Math.min(100, Number(vendor.pct || 0)));
    const recent5 = vendor.ingested_last_5m || 0;
    const recent24 = vendor.ingested_last_24h || 0;
    const lastAgo = formatLastSync(vendor.last_ingest_at);
    const barColor = pct >= 100
        ? 'bg-emerald-500'
        : recent5 > 0
            ? 'bg-accent-500'
            : 'bg-amber-500';

    const job = vendorIngestJob(vendor);
    const queue = vendorIngestQueue(vendor);
    const jobStatus = job?.status;
    const isPending = jobStatus === 'pending';
    const isClaimed = jobStatus === 'claimed' && vendorIngestIsRunning(vendor);
    const isActive = isPending || isClaimed;
    const jobStats = job?.stats || {};
    const jobTotal = Number(jobStats.total || 0);
    const jobProcessed = Number(jobStats.processed || 0);
    const showJobCounts = isClaimed && jobTotal > 0;
    const barPct = showJobCounts
        ? Math.max(2, Math.min(100, Math.round((100 * jobProcessed) / jobTotal)))
        : pct;
    const ahead = queue?.ahead_count || 0;
    const etaLabel = formatEtaShort(queue?.eta_seconds);
    const runningOther = queue?.currently_running && !queue.currently_running.is_this_store
        ? queue.currently_running.store_name
        : null;

    let statusPill = null;
    if (isPending) {
        statusPill = (
            <span className="ml-2 inline-flex items-center rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-700 dark:bg-amber-900/30 dark:text-amber-300">
                queued
            </span>
        );
    } else if (isClaimed) {
        statusPill = (
            <span className="ml-2 inline-flex items-center rounded-full bg-accent-100 px-2 py-0.5 text-xs font-medium text-accent-700 dark:bg-accent-900/30 dark:text-accent-300">
                scraping
            </span>
        );
    } else if (tracking) {
        statusPill = (
            <span className="ml-2 inline-flex items-center rounded-full bg-accent-100 px-2 py-0.5 text-xs font-medium text-accent-700 dark:bg-accent-900/30 dark:text-accent-300">
                tracking live
            </span>
        );
    }

    let queueLine = null;
    if (isPending) {
        const parts = [];
        if (ahead > 0) {
            parts.push(`${ahead} store${ahead === 1 ? '' : 's'} ahead of you`);
        } else {
            parts.push('next in line');
        }
        if (runningOther) parts.push(`scraping "${runningOther}" now`);
        if (etaLabel) {
            parts.push(`starts in ~${etaLabel}`);
        } else if (ahead > 0) {
            parts.push('start time TBD — depends on the runs ahead');
        }
        queueLine = (
            <p className="text-xs text-amber-600 dark:text-amber-300 mt-0.5">
                Pending — {parts.join(' · ')}. This will start on its own when it is your turn.
            </p>
        );
    } else if (showJobCounts) {
        queueLine = (
            <p className="text-xs text-accent-600 dark:text-accent-300 mt-0.5 tabular-nums">
                {jobStats.phase === 'downloading'
                    ? `Downloading ${label} feed… ${jobTotal.toLocaleString()} Pending listing(s) to match.`
                    : `Applying ${label} prices… ${jobProcessed.toLocaleString()}/${jobTotal.toLocaleString()} done · ${Number(jobStats.scraped || 0).toLocaleString()} ok · ${Number(jobStats.failed || 0).toLocaleString()} failed.`}
            </p>
        );
    } else if (isClaimed) {
        queueLine = (
            <p className="text-xs text-accent-600 dark:text-accent-300 mt-0.5">
                Running now — prices will appear here as your upload finishes. You can leave this page open or come back later.
            </p>
        );
    }

    return (
        <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-4 mb-4 shadow-xs">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex items-center gap-3">
                    <span className={`inline-flex h-2.5 w-2.5 rounded-full ${isActive ? 'bg-emerald-500 animate-pulse' : recent5 > 0 ? 'bg-emerald-500' : 'bg-slate-300 dark:bg-slate-600'}`} />
                    <div>
                        <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                            {label}
                            {' '}
                            {runnerLabel}
                            {statusPill}
                        </h3>
                        <p className="text-xs text-slate-500 dark:text-slate-400">
                            {formatNumber(vendor.scraped || 0)}/{formatNumber(vendor.total || 0)} products populated · {isFileVendor ? 'stock updated' : 'last upload'} {lastAgo} · {recent5} in last 5 min · {recent24} in last 24 h
                        </p>
                        {!isFileVendor && (vendor.total || 0) > 0 && !(vendor.scraped > 0) && recent24 === 0 && (
                            <p className="text-xs font-medium text-amber-600 dark:text-amber-400">
                                Nothing populated in the last 24 h. If a scrape has run, open the Logs tab to see why it failed.
                            </p>
                        )}
                        {isFileVendor && (
                            <p className="text-xs text-slate-500 dark:text-slate-400">
                                {vendor.file.has_file
                                    ? `File: ${vendor.file.name || 'uploaded'}${vendor.file.uploaded_at ? ` · uploaded ${formatLastSync(vendor.file.uploaded_at)}` : ''}`
                                    : 'No file uploaded yet — stock cannot update until you upload one.'}
                            </p>
                        )}
                        {queueLine}
                    </div>
                </div>
                {isFileVendor && !isActive && storeId && (
                    <VendorFileButton
                        kind={vendor.file.kind}
                        label={label}
                        storeId={storeId}
                        vendorId={vendor.file.vendor_id}
                        hasFile={vendor.file.has_file}
                        onUploaded={onFileUploaded}
                    />
                )}
                {isActive && (
                    <button
                        type="button"
                        onClick={onStopScrape}
                        disabled={stopping}
                        className="self-start rounded-md border border-rose-200 px-3 py-1.5 text-xs font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-60 dark:border-rose-800 dark:text-rose-300 dark:hover:bg-rose-900/30"
                    >
                        {stopping ? 'Stopping…' : 'Stop Scraping'}
                    </button>
                )}
            </div>
            <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
                <div
                    className={`h-full rounded-full transition-all duration-500 ${showJobCounts ? 'bg-accent-500' : barColor}`}
                    style={{ width: `${barPct}%` }}
                />
            </div>
        </div>
    );
}

/**
 * Server-side catalog scrape for the **current store only** (`state.store_id` must match).
 */
/** Running server scrapes of the store: one per vendor at most (null vendor_id = all vendors). */
function serverScrapeRuns(progress) {
    if (Array.isArray(progress?.server_celery_scrapes)) return progress.server_celery_scrapes;
    return progress?.server_celery_scrape?.active ? [progress.server_celery_scrape] : [];
}

function ServerCeleryScrapeStrip({ state, runs, progressStoreId, selectedStoreId, onStopRun, stopping }) {
    if (!selectedStoreId) return null;
    if (progressStoreId && progressStoreId !== selectedStoreId) return null;
    const list = (Array.isArray(runs) && runs.length ? runs : (state?.active ? [state] : []))
        .filter((r) => r?.active && (!r.store_id || r.store_id === selectedStoreId));
    if (!list.length) return null;
    // One run for all vendors: the single strip as before.
    if (list.length === 1 && !list[0].vendor_id) {
        return <ServerCeleryScrapeRun run={list[0]} />;
    }
    return (
        <div className="mb-4 space-y-2">
            {list.map((run) => (
                <ServerCeleryScrapeRun
                    key={run.task_id || run.vendor_id || 'all'}
                    run={run}
                    compact
                    onStop={onStopRun ? () => onStopRun(run.vendor_id || null, run.vendor_name || null) : null}
                    stopping={stopping}
                />
            ))}
        </div>
    );
}

function ServerCeleryScrapeRun({ run, compact = false, onStop = null, stopping = false }) {
    const state = run;
    const isStopping = state.phase === 'stopping' || Boolean(state.cancel_requested);
    const who = state.vendor_name ? `${state.vendor_name} scrape` : 'vendor scrape';
    const headline = isStopping
        ? `Stopping ${who}`
        : (state.vendor_name ? `${state.vendor_name} scrape (server) running` : 'Live vendor scrape (server) running');
    const pillClass = isStopping
        ? 'bg-rose-200 text-rose-950 dark:bg-rose-900/40 dark:text-rose-100'
        : 'bg-sky-200 text-sky-900 dark:bg-sky-800 dark:text-sky-200';

    return (
        <div className={`rounded-lg border shadow-xs ${compact ? 'p-3' : 'p-4 mb-4'} ${
            isStopping
                ? 'border-rose-200 dark:border-rose-800 bg-rose-50/80 dark:bg-rose-950/30'
                : 'border-sky-200 dark:border-sky-800 bg-sky-50/80 dark:bg-sky-950/30'
        }`}>
            <div className="flex items-start gap-3">
                <span className={`mt-0.5 inline-flex h-2.5 w-2.5 shrink-0 rounded-full ${
                    isStopping ? 'bg-rose-500' : 'bg-sky-500 animate-pulse'
                }`} />
                <div className="min-w-0 flex-1">
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                        {headline}
                        <span className={`ml-2 inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${pillClass}`}>
                            {isStopping ? 'stopping' : 'running'}
                        </span>
                    </h3>
                    <p className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
                        {isStopping
                            ? 'The page currently being fetched may finish. Remaining listings stay Pending. Start Scraping comes back once this goes quiet.'
                            : (compact
                                ? 'Other vendors can be started or stopped on their own.'
                                : 'You can leave this page; product rows update as each item finishes. Use “Stop Scraping” to cancel.')}
                    </p>
                </div>
                {onStop && !isStopping ? (
                    <button
                        type="button"
                        onClick={onStop}
                        disabled={stopping}
                        className="shrink-0 rounded-md border border-rose-200 bg-white px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50 dark:border-rose-900 dark:bg-slate-800 dark:text-rose-300 dark:hover:bg-rose-950/40"
                        title={state.vendor_name ? `Stop only the ${state.vendor_name} scrape` : 'Stop this scrape'}
                    >
                        {state.vendor_name ? `Stop ${state.vendor_name}` : 'Stop'}
                    </button>
                ) : null}
            </div>
        </div>
    );
}

/**
 * Live marketplace push (Manual sync) for the current store — real processed/total counts.
 */
function ManualSyncProgressStrip({ state, progressStoreId, selectedStoreId, onStopSync, stopping }) {
    if (!state?.active || !selectedStoreId) return null;
    if (progressStoreId && progressStoreId !== selectedStoreId) return null;
    if (state.store_id && state.store_id !== selectedStoreId) return null;

    const isQueued = state.phase === 'queued';
    const processed = Number(state.processed || 0);
    const total = Number(state.total || 0);
    const pct = Math.max(0, Math.min(100, Number(state.pct || 0)));
    const syncStep = state.sync_step || (isQueued ? 'queued' : (processed > 0 ? 'bulk_push' : 'queue_build'));
    const writingSheet = /google sheet/i.test(state.status_message || '');
    const stepLabels = {
        queued: 'Queued',
        queue_build: 'Preparing listings',
        bulk_push: writingSheet ? 'Writing Google Sheet' : 'Pushing to marketplace',
        waiting_sears: 'Waiting on Sears',
    };
    const stepLabel = stepLabels[syncStep] || 'Syncing';
    const pushed = Number(state.pushed || 0);
    const failed = Number(state.failed || 0);
    const skipped = Number(state.skipped_no_listing || 0);
    const isWaitingSears = syncStep === 'waiting_sears';
    const isQueueBuild = syncStep === 'queue_build';
    const headline = isQueued ? 'Marketplace sync queued' : 'Marketplace sync running';
    const pillClass = isQueued
        ? 'bg-amber-200 text-amber-950 dark:bg-amber-900/40 dark:text-amber-100'
        : isQueueBuild
            ? 'bg-violet-200 text-violet-950 dark:bg-violet-900/40 dark:text-violet-100'
            : isWaitingSears
                ? 'bg-sky-200 text-sky-950 dark:bg-sky-900/40 dark:text-sky-100'
                : 'bg-emerald-200 text-emerald-900 dark:bg-emerald-900/40 dark:text-emerald-100';
    const barColor = pct >= 100
        ? 'bg-emerald-500'
        : isQueued
            ? 'bg-amber-500'
            : isQueueBuild
                ? 'bg-violet-500'
                : isWaitingSears
                    ? 'bg-sky-500'
                    : 'bg-emerald-500';

    return (
        <div className="rounded-lg border border-emerald-200 dark:border-emerald-800 bg-emerald-50/80 dark:bg-emerald-950/30 p-4 mb-4 shadow-xs">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                <div className="flex items-start gap-3 min-w-0 flex-1">
                <span
                    className={`mt-0.5 inline-flex h-2.5 w-2.5 shrink-0 rounded-full ${
                        isQueued ? 'bg-amber-500' : 'bg-emerald-500 animate-pulse'
                    }`}
                />
                <div className="min-w-0 flex-1">
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                        {headline}
                        <span className={`ml-2 inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${pillClass}`}>
                            {isQueued ? 'queued' : stepLabel}
                        </span>
                    </h3>
                    <p className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
                        {processed.toLocaleString()}/{total.toLocaleString()} processed
                        {' · '}
                        {pushed.toLocaleString()} pushed
                        {' · '}
                        {failed.toLocaleString()} failed
                        {' · '}
                        {skipped.toLocaleString()} skipped (no listing ID)
                    </p>
                    {state.status_message ? (
                        <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5 truncate" title={state.status_message}>
                            {state.status_message}
                        </p>
                    ) : null}
                    {!isQueued && isQueueBuild && (
                        <p className="text-xs text-violet-700 dark:text-violet-300 mt-0.5">
                            Preparing listings — the bar moves as each listing is counted. Use Stop Syncing to cancel.
                        </p>
                    )}
                    {!isQueued && !isWaitingSears && !isQueueBuild && (
                        <p className="text-xs text-emerald-700 dark:text-emerald-300 mt-0.5">
                            {writingSheet
                                ? 'Writing price and stock into the Kogan Google Sheet. You can leave this page — use Stop Syncing to cancel.'
                                : 'Pushing local prices and stock to your marketplace. You can leave this page — use Stop Syncing to cancel.'}
                        </p>
                    )}
                    {isWaitingSears && (
                        <p className="text-xs text-sky-700 dark:text-sky-300 mt-0.5">
                            Sears is processing your feed — this can take several minutes per batch. Use Stop Syncing to cancel.
                        </p>
                    )}
                    {isQueued && (
                        <p className="text-xs text-amber-700 dark:text-amber-300 mt-0.5">
                            Waiting for the sync worker — your job will start automatically. Do not click Manual sync again.
                        </p>
                    )}
                </div>
                </div>
                <button
                    type="button"
                    onClick={onStopSync}
                    disabled={stopping}
                    className="self-start shrink-0 rounded-md border border-rose-200 px-3 py-1.5 text-xs font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-60 dark:border-rose-800 dark:text-rose-300 dark:hover:bg-rose-900/30"
                >
                    {stopping ? 'Stopping…' : 'Stop Syncing'}
                </button>
            </div>
            <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
                <div
                    className={`h-full rounded-full transition-all duration-500 ${barColor}`}
                    style={{ width: `${pct}%` }}
                />
            </div>
        </div>
    );
}

const CATALOG_VIEWS = new Set(['stores', 'history', 'products', 'logs', 'created']);

/** Read Catalog filters from the query string so a reload reopens the same store and search. */
function catalogQueryState(searchParams) {
    const store = searchParams.get('store') || '';
    const q = (searchParams.get('q') || '').trim();
    const status = searchParams.get('status') || '';
    const viewParam = searchParams.get('view') || '';
    const view = CATALOG_VIEWS.has(viewParam) ? viewParam : (store ? 'products' : 'stores');
    const pageRaw = Number.parseInt(searchParams.get('page') || '1', 10);
    const page = Number.isFinite(pageRaw) && pageRaw > 0 ? pageRaw : 1;
    return { store, q, status, view, page };
}

export default function Catalog() {
    const [searchParams, setSearchParams] = useSearchParams();
    const initialQueryRef = useRef(null);
    if (initialQueryRef.current === null) initialQueryRef.current = catalogQueryState(searchParams);
    /** Skip one URL→state pass after we write the query string ourselves. */
    const skipUrlApplyRef = useRef(false);
    const [storeList, setStoreList] = useState([]);
    const [marketplaces, setMarketplaces] = useState([]);
    const [selectedStore, setSelectedStore] = useState(() => initialQueryRef.current.store);
    const [selectedMarketplace, setSelectedMarketplace] = useState('');
    const [viewMode, setViewMode] = useState(() => initialQueryRef.current.view);
    const [uploads, setUploads] = useState([]);
    const [products, setProducts] = useState([]);
    const [search, setSearch] = useState(() => initialQueryRef.current.q.trim());
    const [statusFilter, setStatusFilter] = useState(() => initialQueryRef.current.status);
    const [loading, setLoading] = useState(true);
    const [uploadsLoading, setUploadsLoading] = useState(false);
    const [uploadsError, setUploadsError] = useState('');
    const [uploadsReloadNonce, setUploadsReloadNonce] = useState(0);
    const uploadsFetchGenRef = useRef(0);
    /** True while the active products page request is in flight. */
    const [productsFetching, setProductsFetching] = useState(false);
    const [uploading, setUploading] = useState(false);
    const [syncing, setSyncing] = useState(false);
    const [flowStatus, setFlowStatus] = useState(''); // file uploaded | ready to sync | syncing | success | failed
    const [message, setMessage] = useState('');
    const [uploadModalOpen, setUploadModalOpen] = useState(false);
    const [createListingOpen, setCreateListingOpen] = useState(false);
    const [bulkListingOpen, setBulkListingOpen] = useState(false);
    const [marketplaceLookupOpen, setMarketplaceLookupOpen] = useState(false);
    const [createdReloadNonce, setCreatedReloadNonce] = useState(0);
    const [mydealUploadOpen, setMydealUploadOpen] = useState(false);
    const [autoBotOpen, setAutoBotOpen] = useState(false);
    const [temporaryOfsOpen, setTemporaryOfsOpen] = useState(false);
    const [mydealDownloadOpen, setMydealDownloadOpen] = useState(false);
    const [mydealDownloading, setMydealDownloading] = useState(false);
    const [mydealMarketplaceOpen, setMydealMarketplaceOpen] = useState(false);
    // Vendor split for the Download templates menu: { storeId, loading, list, error }
    const [mydealVendors, setMydealVendors] = useState({ storeId: null, loading: false, list: [], error: '' });
    const [deleteStoreConfirm, setDeleteStoreConfirm] = useState(null);
    const [deletingStoreId, setDeletingStoreId] = useState(null);
    const [resettingId, setResettingId] = useState(null);
    const [syncingUploadId, setSyncingUploadId] = useState(null);
    const [replaceCatalogOnSync, setReplaceCatalogOnSync] = useState(false);
    const [scraping, setScraping] = useState(false);
    const [scrapingUploadId, setScrapingUploadId] = useState(null);
    const [deleteUploadConfirm, setDeleteUploadConfirm] = useState(null);
    const [deletingUploadId, setDeletingUploadId] = useState(null);
    /** Managed Upload history delete: always app + marketplace for matching SKUs. */
    const [deleteListingUploadConfirm, setDeleteListingUploadConfirm] = useState(null);
    const [deletingListingUploadId, setDeletingListingUploadId] = useState(null);
    const [modalFile, setModalFile] = useState(null);
    const [progress, setProgress] = useState(0);
    const progressRef = useRef(null);
    const [currentPage, setCurrentPage] = useState(() => initialQueryRef.current.page);
    const PRODUCTS_PER_PAGE = 25;
    const [totalProductCount, setTotalProductCount] = useState(0);
    /** Bumped after catalog sync so the Products tab refetches (even if you stayed on this tab). */
    const [catalogMutationNonce, setCatalogMutationNonce] = useState(0);
    const [debouncedSearch, setDebouncedSearch] = useState(() => initialQueryRef.current.q.trim());
    const productsFetchGenRef = useRef(0);
    /** Last store|search|status key. A change requests page 1; only a store change clears rows. */
    const productsListBaseKeyRef = useRef('');
    /** Page used for the last products request. Distinguishes a filter change from a URL page change. */
    const lastRequestedPageRef = useRef(initialQueryRef.current.page);
    /** Increments each merged live poll (used to throttle store-list refetch). */
    const livePollBurstRef = useRef(0);
    const [exportScope, setExportScope] = useState('all');
    const [exportDownloading, setExportDownloading] = useState(false);
    const [manualPushLoading, setManualPushLoading] = useState(false);
    const [criticalModalOpen, setCriticalModalOpen] = useState(false);
    const [criticalChoice, setCriticalChoice] = useState(CRITICAL_ACTION_OPTIONS[0]);
    const [criticalLoading, setCriticalLoading] = useState(false);
    const [resetPendingModalOpen, setResetPendingModalOpen] = useState(false);
    const [resetPendingLoading, setResetPendingLoading] = useState(false);
    const [resetPendingChoice, setResetPendingChoice] = useState(
        () => RESET_PENDING_OPTIONS.find((opt) => opt.scope === 'all'),
    );
    // '' = all vendors; otherwise one vendor id (Reset status window).
    const [resetPendingVendorId, setResetPendingVendorId] = useState('');
    const [activityLogs, setActivityLogs] = useState([]);
    const [logsLoading, setLogsLoading] = useState(false);
    const [liveRefreshUntil, setLiveRefreshUntil] = useState(0);

    // ---- Live scrape progress (used for HEB ingest tracking + status strip) ----
    // scrapeProgress is the latest GET /catalog/scrape/progress/ payload.
    // trackingScrape keeps the Scrape button in a "working" state until every
    // HEB mapping has been populated from the desktop runner's ingest feed, so
    // clicking it doesn't flash "0/879 done" and silently return to idle.
    const [scrapeProgress, setScrapeProgress] = useState(null);
    const [trackingScrape, setTrackingScrape] = useState(false);
    const trackingScrapeRef = useRef(false);
    useEffect(() => { trackingScrapeRef.current = trackingScrape; }, [trackingScrape]);
    const [trackingServerScrape, setTrackingServerScrape] = useState(false);
    const trackingServerScrapeRef = useRef(false);
    useEffect(() => { trackingServerScrapeRef.current = trackingServerScrape; }, [trackingServerScrape]);
    const [pushListingsProgress, setPushListingsProgress] = useState(null);
    const [trackingManualPush, setTrackingManualPush] = useState(false);
    const trackingManualPushRef = useRef(false);
    useEffect(() => { trackingManualPushRef.current = trackingManualPush; }, [trackingManualPush]);
    const [stoppingScrape, setStoppingScrape] = useState(false);
    const [stoppingSync, setStoppingSync] = useState(false);
    // Row IDs whose sync_status just changed — used to flash the row yellow.
    const [flashingRowIds, setFlashingRowIds] = useState(() => new Set());
    const prevStatusRef = useRef(new Map()); // product.id -> last seen sync_status
    const flashTimersRef = useRef(new Map()); // product.id -> timeout id

    const { setSidebarActivity, clearSidebarActivity, clearCatalogActivities } = useSidebarActivity();

    const selectedStoreData = storeList.find((s) => s.id === selectedStore);
    const isMydealStore = isMydealMarketplace(selectedStoreData);
    // Managed (full_store) stores get Create Listing / Bulk Listing and a
    // "Created products" view alongside the regular vendor catalog flow.
    const isManagedStore = selectedStoreData?.management_mode === 'full_store';
    const storeVendors = Array.isArray(selectedStoreData?.vendors) ? selectedStoreData.vendors : [];
    // Only show Pack QTY / Prep Fees / Shipping Fees columns when the store
    // has at least one ``margin_type='fixed'`` tier configured. The backend
    // (CatalogStoresView) exposes this via ``has_fixed_tier`` so we don't
    // need a separate round-trip to the pricing-settings endpoint.
    const showFixedColumns = Boolean(selectedStoreData?.has_fixed_tier);
    // Store id can come from the URL before the store list returns. Wait until
    // the record is loaded so a managed store does not flash the vendor table.
    const catalogProductsReady = Boolean(selectedStoreData) && !isManagedStore;

    useEffect(
        () => () => {
            clearCatalogActivities();
        },
        [clearCatalogActivities],
    );

    // Re-fetch the current product page with the active filters. Used after
    // mutations (reset status, scrape, manual push, critical action, inline
    // edits) so the visible rows reflect server state without loading every
    // product across every page.
    const refreshProducts = useCallback(() => {
        if (!selectedStore || viewMode !== 'products') return;
        // Do not bump the generation. A search/status fetch owns the generation
        // and must win over a live-scrape poll that started with older filters.
        const gen = productsFetchGenRef.current;
        const page = currentPage;
        getProducts(selectedStore, {
            page,
            pageSize: PRODUCTS_PER_PAGE,
            q: debouncedSearch,
            status: statusFilter,
        })
            .then((res) => {
                if (gen !== productsFetchGenRef.current) return;
                setProducts(Array.isArray(res.data) ? res.data : []);
                setTotalProductCount(Number.isFinite(res.count) ? res.count : 0);
            })
            .catch((err) => {
                if (gen !== productsFetchGenRef.current) return;
                if (err.response?.status === 404 && page > 1) setCurrentPage(1);
            });
    }, [selectedStore, viewMode, currentPage, debouncedSearch, statusFilter]);

    const refreshActivityLogs = useCallback(() => {
        if (!selectedStore) return Promise.resolve();
        const storeData = storeList.find((s) => s.id === selectedStore);
        const managed = storeData?.management_mode === 'full_store';
        const catalogReq = getCatalogActivityLogs(selectedStore)
            .then((res) => (Array.isArray(res.data) ? res.data : []))
            .catch(() => []);
        const listingReq = managed
            ? getListingUploads(selectedStore, { scope: 'logs' })
                .then((res) => (Array.isArray(res.data) ? res.data : []))
                .catch(() => [])
            : Promise.resolve([]);
        return Promise.all([catalogReq, listingReq]).then(([catalog, listing]) => {
            setActivityLogs(mergeActivityLogs(catalog, listing));
        });
    }, [selectedStore, storeList]);

    const handleInventoryMessage = useCallback((msg, variant) => {
        setMessage(msg);
        setFlowStatus(variant === 'error' ? 'failed' : 'success');
    }, []);

    const refreshLiveData = useCallback((opts = {}) => {
        if (!selectedStore) return;
        const skipStores = Boolean(opts.skipStores);
        const skipProducts = Boolean(opts.skipProducts);
        const skipUploads = Boolean(opts.skipUploads);
        if (!skipStores) {
            getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
        }
        if (!skipUploads && viewMode === 'history') {
            const storeData = storeList.find((s) => s.id === selectedStore);
            const managed = storeData?.management_mode === 'full_store';
            const req = managed
                ? getListingUploads(selectedStore, { scope: 'history' })
                : getCatalogUploads(selectedStore);
            req
                .then((r) => setUploads(Array.isArray(r.data) ? r.data : []))
                .catch(() => {});
        }
        if (viewMode === 'products' && !skipProducts) {
            refreshProducts();
        } else if (viewMode === 'logs') {
            refreshActivityLogs().catch(() => {});
        }
    }, [selectedStore, selectedMarketplace, viewMode, refreshProducts, refreshActivityLogs, storeList]);

    const fetchUploadHistory = useCallback((storeId, signal, { silent = false } = {}) => {
        const id = ++uploadsFetchGenRef.current;
        const storeData = storeList.find((s) => s.id === storeId);
        const managed = storeData?.management_mode === 'full_store';
        if (!silent) {
            setUploadsLoading(true);
            setUploadsError('');
        }
        const req = managed
            ? getListingUploads(storeId, { scope: 'history' })
            : getCatalogUploads(storeId, { signal });
        req
            .then((res) => {
                if (id !== uploadsFetchGenRef.current) return;
                setUploads(Array.isArray(res.data) ? res.data : []);
                if (silent) setUploadsError('');
            })
            .catch((err) => {
                if (err.code === 'ERR_CANCELED' || err.name === 'CanceledError' || err.name === 'AbortError') return;
                if (id !== uploadsFetchGenRef.current) return;
                // Keep existing rows on throttle — clearing looks like data was deleted.
                if (err.response?.status === 429) {
                    setUploadsError(formatCatalogError(err));
                    return;
                }
                if (silent) return;
                setUploads([]);
                setUploadsError(formatCatalogError(err) || 'Could not load upload history.');
            })
            .finally(() => {
                if (id !== uploadsFetchGenRef.current) return;
                if (!silent) setUploadsLoading(false);
            });
    }, [storeList]);

    useEffect(() => {
        getMarketplaces()
            .then((res) => setMarketplaces(Array.isArray(res.data?.results || res.data) ? (res.data.results || res.data) : []))
            .catch(() => setMarketplaces([]));
    }, []);

    useEffect(() => {
        setLoading(true);
        getCatalogStores(selectedMarketplace || null)
            .then((res) => setStoreList(Array.isArray(res.data) ? res.data : []))
            .catch((err) => {
                if (err.response?.status === 429) {
                    setMessage(formatCatalogError(err));
                    return;
                }
                setStoreList([]);
            })
            .finally(() => setLoading(false));
    }, [selectedMarketplace]);

    // Keep store, search, status, tab, and page in the URL so reload and back/forward
    // reopen the same filtered product list. Dashboard links use ?store=&status=.
    useEffect(() => {
        if (skipUrlApplyRef.current) {
            skipUrlApplyRef.current = false;
            return;
        }
        const next = catalogQueryState(searchParams);
        setSelectedStore((prev) => (String(prev) === String(next.store) ? prev : next.store));
        setSearch((prev) => (prev === next.q ? prev : next.q));
        setDebouncedSearch((prev) => (prev === next.q.trim() ? prev : next.q.trim()));
        setStatusFilter((prev) => (prev === next.status ? prev : next.status));
        setViewMode((prev) => (prev === next.view ? prev : next.view));
        setCurrentPage((prev) => (prev === next.page ? prev : next.page));
    }, [searchParams]);

    useEffect(() => {
        if (!selectedStore || !storeList.length) return;
        const match = storeList.find((s) => String(s.id) === String(selectedStore));
        if (match && selectedStore !== match.id) setSelectedStore(match.id);
    }, [selectedStore, storeList]);

    useEffect(() => {
        const next = new URLSearchParams(searchParams);
        const setOrDelete = (key, value) => {
            if (value) next.set(key, String(value));
            else next.delete(key);
        };
        if (selectedStore) {
            setOrDelete('store', selectedStore);
            setOrDelete('q', debouncedSearch);
            setOrDelete('status', statusFilter);
            setOrDelete('view', viewMode === 'stores' ? '' : viewMode);
            setOrDelete('page', viewMode === 'products' && currentPage > 1 ? String(currentPage) : '');
        } else {
            next.delete('store');
            next.delete('q');
            next.delete('status');
            next.delete('view');
            next.delete('page');
        }
        if (next.toString() === searchParams.toString()) return;
        skipUrlApplyRef.current = true;
        setSearchParams(next, { replace: true });
    }, [selectedStore, debouncedSearch, statusFilter, viewMode, currentPage, searchParams, setSearchParams]);

    useEffect(() => {
        if (!selectedStore || viewMode !== 'history') return undefined;
        const ac = new AbortController();
        fetchUploadHistory(selectedStore, ac.signal);
        return () => ac.abort();
    }, [selectedStore, viewMode, uploadsReloadNonce, fetchUploadHistory]);

    const listingUploadPending = Boolean(
        isManagedStore
        && uploads.some((u) => u.status === 'pending' || u.status === 'processing' || u.status === 'fetching'),
    );
    const catalogIngestPending = Boolean(
        !isManagedStore
        && uploads.some((u) => u.status === 'ingesting' || u.status === 'processing'),
    );

    useEffect(() => {
        if (!selectedStore || !listingUploadPending) return undefined;
        const tick = () => {
            fetchUploadHistory(selectedStore, undefined, { silent: true });
            setCreatedReloadNonce((n) => n + 1);
        };
        const id = setInterval(tick, 3000);
        return () => clearInterval(id);
    }, [selectedStore, listingUploadPending, fetchUploadHistory]);

    // Catalog file ingest returns immediately and finishes on a worker.
    // Keep Upload history moving so Ingesting does not look frozen at 0 items.
    useEffect(() => {
        if (!selectedStore || viewMode !== 'history' || !catalogIngestPending) return undefined;
        const tick = () => fetchUploadHistory(selectedStore, undefined, { silent: true });
        const id = setInterval(tick, 3000);
        return () => clearInterval(id);
    }, [selectedStore, viewMode, catalogIngestPending, fetchUploadHistory]);

    const seenIngestingIdsRef = useRef(new Set());
    useEffect(() => {
        const ingestingNow = new Set(
            uploads.filter((u) => u.status === 'ingesting').map((u) => u.id),
        );
        const finishedIds = [...seenIngestingIdsRef.current].filter((id) => !ingestingNow.has(id));
        if (finishedIds.length > 0) {
            const finished = uploads.filter((u) => finishedIds.includes(u.id));
            const failed = finished.find((u) => u.status === 'failed');
            const ready = finished.find((u) => u.status === 'validated' || u.status === 'pending');
            if (failed) {
                setFlowStatus('failed');
                setMessage(failed.error_summary || 'File processing failed. Check Upload history for the reason.');
            } else if (ready) {
                setFlowStatus('ready to sync');
                setMessage(catalogFileReadyMessage(ready));
            }
        }
        seenIngestingIdsRef.current = ingestingNow;
    }, [uploads]);

    // Debounce the search box so typing doesn't fire a request per keystroke.
    // Page resets in the same update so the fetch never uses the previous page.
    useEffect(() => {
        const next = search.trim();
        if (next === debouncedSearch) return undefined;
        const t = setTimeout(() => {
            setDebouncedSearch(next);
            setCurrentPage(1);
        }, 250);
        return () => clearTimeout(t);
    }, [search, debouncedSearch]);

    // Fetch one page of products from the server — this is the hot path
    // that used to take 40+ seconds because the old code looped through
    // every page up to 40,000 items before rendering. Now we fetch exactly
    // PRODUCTS_PER_PAGE rows, push search / status filters down to SQL,
    // and show the page as soon as it arrives.
    useEffect(() => {
        if (!selectedStore || viewMode !== 'products' || !catalogProductsReady) return undefined;
        const listBaseKey = `${selectedStore}|${debouncedSearch}|${statusFilter}`;
        const previousKey = productsListBaseKeyRef.current;
        let page = currentPage;
        if (previousKey !== listBaseKey) {
            const previousStore = previousKey ? previousKey.slice(0, previousKey.indexOf('|')) : '';
            if (previousStore && previousStore !== String(selectedStore)) {
                setProducts([]);
                setTotalProductCount(0);
            }
            productsListBaseKeyRef.current = listBaseKey;
            // Same page number as the previous filter means the page was not
            // updated with this filter (stale page). Request page 1. A URL
            // back/forward that changes the filter and the page together is honored.
            if (previousKey && currentPage === lastRequestedPageRef.current) {
                page = 1;
                if (currentPage !== 1) setCurrentPage(1);
            }
        }
        lastRequestedPageRef.current = page;

        const gen = ++productsFetchGenRef.current;
        const ac = new AbortController();
        setProductsFetching(true);
        getProducts(selectedStore, {
            page,
            pageSize: PRODUCTS_PER_PAGE,
            q: debouncedSearch,
            status: statusFilter,
            signal: ac.signal,
        })
            .then((res) => {
                if (gen !== productsFetchGenRef.current) return;
                setProducts(Array.isArray(res.data) ? res.data : []);
                setTotalProductCount(Number.isFinite(res.count) ? res.count : 0);
            })
            .catch((err) => {
                if (ac.signal.aborted || err.code === 'ERR_CANCELED' || err.name === 'CanceledError' || err.name === 'AbortError') return;
                if (gen !== productsFetchGenRef.current) return;
                if (err.response?.status === 404 && page > 1) {
                    setCurrentPage(1);
                    return;
                }
                if (err.response?.status === 429) {
                    setMessage(formatCatalogError(err));
                    return;
                }
                setMessage(formatCatalogError(err));
            })
            .finally(() => {
                if (gen === productsFetchGenRef.current) setProductsFetching(false);
            });
        return () => ac.abort();
    }, [selectedStore, viewMode, currentPage, debouncedSearch, statusFilter, catalogMutationNonce, catalogProductsReady]);

    // Back-forward cache restores the page without remounting. Re-read the list
    // with the filters already on screen.
    useEffect(() => {
        const onPageShow = (event) => {
            if (event.persisted) refreshProducts();
        };
        window.addEventListener('pageshow', onPageShow);
        return () => window.removeEventListener('pageshow', onPageShow);
    }, [refreshProducts]);

    useEffect(() => {
        if (!selectedStore || viewMode !== 'logs') return;
        setLogsLoading(true);
        setMessage('');
        refreshActivityLogs()
            .catch((err) => {
                if (err.response?.status !== 429) {
                    setActivityLogs([]);
                }
                setMessage(formatCatalogError(err));
            })
            .finally(() => setLogsLoading(false));
    }, [selectedStore, viewMode, refreshActivityLogs]);

    useEffect(() => {
        if (loading && !selectedStore) {
            setSidebarActivity('catalog-stores', {
                title: 'Loading stores',
                description: 'Fetching your stores so you can open the catalog.',
            });
        } else {
            clearSidebarActivity('catalog-stores');
        }
    }, [loading, selectedStore, setSidebarActivity, clearSidebarActivity]);

    useEffect(() => {
        if (uploadsLoading && selectedStore && viewMode === 'history') {
            setSidebarActivity('catalog-uploads', {
                title: 'Upload history',
                description: 'Loading past file uploads for this store from the server.',
            });
        } else {
            clearSidebarActivity('catalog-uploads');
        }
    }, [uploadsLoading, selectedStore, viewMode, setSidebarActivity, clearSidebarActivity]);

    useEffect(() => {
        const bootstrapping =
            productsFetching
            && selectedStore
            && viewMode === 'products'
            && products.length === 0;
        if (bootstrapping) {
            setSidebarActivity('catalog-products', {
                title: 'Product listings',
                description: 'Loading the first page from the server…',
            });
        } else {
            clearSidebarActivity('catalog-products');
        }
    }, [productsFetching, products.length, selectedStore, viewMode, setSidebarActivity, clearSidebarActivity]);

    useEffect(() => {
        if (logsLoading && selectedStore && viewMode === 'logs') {
            setSidebarActivity('catalog-logs', {
                title: 'Activity logs',
                description: 'Loading recent catalog and sync activity for this store.',
            });
        } else {
            clearSidebarActivity('catalog-logs');
        }
    }, [logsLoading, selectedStore, viewMode, setSidebarActivity, clearSidebarActivity]);

    useEffect(() => {
        if (exportDownloading) {
            setSidebarActivity('catalog-export', {
                title: 'Export',
                description: 'Building your CSV file. The download will start when ready.',
            });
        } else {
            clearSidebarActivity('catalog-export');
        }
    }, [exportDownloading, setSidebarActivity, clearSidebarActivity]);

    useEffect(() => {
        if (criticalLoading) {
            setSidebarActivity('catalog-critical', {
                title: criticalChoice?.modalTitle || 'Critical action',
                description: 'Updating stock and marketplace. Please wait.',
            });
        } else {
            clearSidebarActivity('catalog-critical');
        }
    }, [criticalLoading, criticalChoice, setSidebarActivity, clearSidebarActivity]);

    useEffect(() => {
        if (flowStatus === 'syncing' || flowStatus === 'scraping') {
            const title =
                flowStatus === 'scraping' ? 'Scraping vendor data' : 'Sync & marketplace';
            setSidebarActivity('catalog-flow', {
                title,
                description:
                    message ||
                    (flowStatus === 'scraping'
                        ? 'Re-fetching vendor price and stock from your URLs.'
                        : 'Talking to the marketplace and background workers.'),
                progress: progress > 0 ? progress : null,
            });
        } else {
            clearSidebarActivity('catalog-flow');
        }
    }, [flowStatus, message, progress, setSidebarActivity, clearSidebarActivity]);

    useEffect(() => {
        if (flowStatus === 'success') {
            // Keep UI fresh after success: Celery can finish a few seconds after the API returns,
            // and store-wide scrapes may update many rows.
            setLiveRefreshUntil(Date.now() + 120000);
        }
    }, [flowStatus]);

    useEffect(() => {
        if (!selectedStore) return undefined;
        const activeFlow = flowStatus === 'syncing' || flowStatus === 'scraping';
        const inGraceWindow = liveRefreshUntil > Date.now();
        // Single interval: scrape progress + catalog data. Wider spacing and throttled
        // store-list refetch reduce UI/API load while workers are busy.
        const serverScrapeActive = Boolean(scrapeProgress?.server_celery_scrape?.active);
        const manualPushActive = Boolean(pushListingsProgress?.active);
        const needsLivePolling = activeFlow || inGraceWindow || trackingScrape || trackingServerScrape
            || serverScrapeActive || trackingManualPush || manualPushActive;
        if (!needsLivePolling) return undefined;

        let cancelled = false;
        let graceTimeoutId = null;

        const poll = () => {
            if (cancelled) return;
            const storeId = selectedStore;
            livePollBurstRef.current += 1;
            const burst = livePollBurstRef.current;
            getScrapeProgress(storeId)
                .then((res) => {
                    if (cancelled) return;
                    const data = res.data || null;
                    if (data?.store_id && data.store_id !== storeId) return;
                    setScrapeProgress(data);
                })
                .catch(() => { /* transient — retry next tick */ });
            getPushListingsProgress(storeId)
                .then((res) => {
                    if (cancelled) return;
                    const data = res.data || null;
                    if (data?.store_id && data.store_id !== storeId) return;
                    setPushListingsProgress(data);
                })
                .catch((err) => {
                    if (cancelled) return;
                    // Poll quietly on throttle — avoid toast spam every 15s.
                    if (err.response?.status === 429) return;
                });
            const manualActive = trackingManualPushRef.current;
            // During live scrape: poll progress every tick; refresh product rows
            // less often; never hit upload-history on the Products tab.
            const skipProducts = manualActive || (burst % 3 !== 0);
            refreshLiveData({
                skipStores: burst % 4 !== 0,
                skipProducts,
                skipUploads: viewMode !== 'history',
            });
        };

        poll();
        const intervalId = setInterval(
            poll,
            (trackingManualPush || manualPushActive) ? 3000 : 15000,
        );
        if (!activeFlow && !trackingScrape && !trackingServerScrape && !trackingManualPush && inGraceWindow) {
            graceTimeoutId = setTimeout(() => {
                cancelled = true;
                clearInterval(intervalId);
            }, Math.max(0, liveRefreshUntil - Date.now()));
        }

        return () => {
            cancelled = true;
            clearInterval(intervalId);
            if (graceTimeoutId) clearTimeout(graceTimeoutId);
        };
    }, [
        selectedStore,
        viewMode,
        flowStatus,
        liveRefreshUntil,
        trackingScrape,
        trackingServerScrape,
        trackingManualPush,
        scrapeProgress?.server_celery_scrape?.active,
        pushListingsProgress?.active,
        refreshLiveData,
    ]);

    // One progress fetch when opening Products; clear stale payload from other stores first.
    useEffect(() => {
        if (!selectedStore || viewMode !== 'products') {
            setScrapeProgress(null);
            setPushListingsProgress(null);
            return undefined;
        }
        setScrapeProgress(null);
        setPushListingsProgress(null);
        let cancelled = false;
        getScrapeProgress(selectedStore)
            .then((res) => {
                if (cancelled) return;
                const data = res.data || null;
                if (data?.store_id && data.store_id !== selectedStore) return;
                setScrapeProgress(data);
            })
            .catch(() => { /* ignore */ });
        getPushListingsProgress(selectedStore)
            .then((res) => {
                if (cancelled) return;
                const data = res.data || null;
                if (data?.store_id && data.store_id !== selectedStore) return;
                setPushListingsProgress(data);
            })
            .catch(() => { /* ignore */ });
        return () => { cancelled = true; };
    }, [selectedStore, viewMode]);

    // Auto-stop tracking when every desktop-runner vendor the store uses has
    // either completed, failed, been cancelled, or has no pending rows left.
    // Works uniformly for HEB, Costco, and any future ingest-only vendor.
    useEffect(() => {
        if (!trackingScrape || !scrapeProgress) return;
        const vendors = getVendorSummaries(scrapeProgress).filter(isNonLiveVendor);
        const rawVendors = scrapeProgress?.vendors || {};
        const hasActiveDesktopJob = Object.values(rawVendors).some((v) => {
            if (v?.runner === 'live') return false;
            const st = v?.job?.status;
            return st === 'pending' || st === 'claimed';
        }) || ['pending', 'claimed'].includes(scrapeProgress?.heb_job?.status);

        if (vendors.length === 0 && !hasActiveDesktopJob) {
            setTrackingScrape(false);
            if (!scrapeProgress?.server_celery_scrape?.active) {
                setFlowStatus('');
            }
            return;
        }
        if (vendors.length === 0) {
            return;
        }
        const active = getActiveVendor(vendors);
        const activeLabel = vendorName(active?.label || active?.code) || 'Vendor';
        const jobStatus = vendorIngestJob(active)?.status;
        if (jobStatus === 'cancelled') {
            setTrackingScrape(false);
            setFlowStatus('');
            setMessage(`${activeLabel} price check was cancelled.`);
            return;
        }
        if (jobStatus === 'failed') {
            setTrackingScrape(false);
            setFlowStatus('failed');
            setMessage(`${activeLabel} price check failed on your computer.`);
            return;
        }
        if (jobStatus === 'done') {
            setTrackingScrape(false);
            setFlowStatus('success');
            return;
        }
        const allDone = vendors.every(
            (v) => vendorSyncPending(v) === 0 && !vendorIngestIsRunning(v) && (v.total || 0) > 0,
        );
        if (allDone) {
            setTrackingScrape(false);
            setFlowStatus('success');
            const parts = vendors.map(
                (v) => `${v.total} ${vendorName(v.label || v.code)}`,
            );
            setMessage(
                `Done. ${parts.join(' + ')} product(s) now have prices from your computer.`,
            );
        }
    }, [trackingScrape, scrapeProgress]);

    // Whenever the products list updates, flash any row whose sync_status just
    // changed. A brief yellow background tells the user "this just updated".
    useEffect(() => {
        if (!Array.isArray(products) || products.length === 0) return;
        const prev = prevStatusRef.current;
        const changed = [];
        for (const p of products) {
            const id = p.id;
            const nowStatus = p.sync_status || 'pending';
            const before = prev.get(id);
            if (before !== undefined && before !== nowStatus) {
                changed.push(id);
            }
            prev.set(id, nowStatus);
        }
        if (changed.length === 0) return;
        setFlashingRowIds((old) => {
            const next = new Set(old);
            for (const id of changed) next.add(id);
            return next;
        });
        for (const id of changed) {
            const existing = flashTimersRef.current.get(id);
            if (existing) clearTimeout(existing);
            const t = setTimeout(() => {
                setFlashingRowIds((old) => {
                    if (!old.has(id)) return old;
                    const next = new Set(old);
                    next.delete(id);
                    return next;
                });
                flashTimersRef.current.delete(id);
            }, 1600);
            flashTimersRef.current.set(id, t);
        }
    }, [products]);

    // Clean up any in-flight flash timers on unmount.
    useEffect(() => () => {
        for (const t of flashTimersRef.current.values()) clearTimeout(t);
        flashTimersRef.current.clear();
    }, []);

    const handleBackToStores = () => {
        setSelectedStore('');
        setViewMode('stores');
        setFlowStatus('');
        setMessage('');
    };

    const handleBackToHistory = () => {
        setViewMode('history');
        setFlowStatus('');
    };

    const retryUploadHistory = () => setUploadsReloadNonce((n) => n + 1);

    const handleViewProducts = () => {
        setViewMode('products');
    };

    const handleDeleteStore = (store) => {
        if (!store) return;
        setDeletingStoreId(store.id);
        deleteStore(store.id)
            .then(() => {
                setDeleteStoreConfirm(null);
                if (selectedStore === store.id) {
                    setSelectedStore('');
                    setViewMode('stores');
                }
                setMessage(`Store "${store.name}" deleted.`);
                getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
            })
            .catch((err) => setMessage(formatCatalogError(err) || 'Failed to delete store'))
            .finally(() => setDeletingStoreId(null));
    };

    const handleResetSyncStatus = (product) => {
        if (!selectedStore) return;
        setResettingId(product.id);
        resetProductSyncStatus(selectedStore, product.id)
            .then(() => {
                setMessage(`Reset ${product.sku}. Ready to retry sync.`);
                refreshProducts();
            })
            .catch((err) => setMessage(formatCatalogError(err) || 'Reset failed'))
            .finally(() => setResettingId(null));
    };

    // Inline edit for Pack QTY / Prep Fees / Shipping Fees. Optimistically
    // updates the row, then persists via PATCH. On failure we re-throw so the
    // cell editor can revert its saving state.
    const handleUpdateProductField = useCallback(
        (product, field, value) => {
            if (!selectedStore) return Promise.reject(new Error('No store selected'));
            const prevValue = product[field];
            setProducts((list) =>
                list.map((p) => (p.id === product.id ? { ...p, [field]: value } : p)),
            );
            return updateProductMapping(selectedStore, product.id, { [field]: value })
                .then((res) => {
                    const updated = res?.data;
                    if (updated && typeof updated === 'object') {
                        setProducts((list) =>
                            list.map((p) => (p.id === product.id ? { ...p, ...updated } : p)),
                        );
                    }
                })
                .catch((err) => {
                    setProducts((list) =>
                        list.map((p) => (p.id === product.id ? { ...p, [field]: prevValue } : p)),
                    );
                    setMessage(formatCatalogError(err) || `Failed to update ${field}`);
                    throw err;
                });
        },
        [selectedStore],
    );

    const startProgress = useCallback(() => {
        setProgress(0);
        if (progressRef.current) clearInterval(progressRef.current);
        let p = 0;
        let tick = 0;
        progressRef.current = setInterval(() => {
            tick++;
            const speed = tick < 5 ? 0.02 : tick < 20 ? 0.008 : tick < 60 ? 0.003 : 0.001;
            p += (95 - p) * speed;
            setProgress(Math.min(Math.round(p), 95));
        }, 1800);
    }, []);

    const finishProgress = useCallback((success = true) => {
        if (progressRef.current) clearInterval(progressRef.current);
        progressRef.current = null;
        setProgress(success ? 100 : 0);
        if (success) setTimeout(() => setProgress(0), 1500);
    }, []);

    const handleUpload = (file) => {
        if (!selectedStore) {
            setMessage('Please select a store first.');
            return;
        }
        setUploading(true);
        setFlowStatus('');
        setMessage('Uploading catalog…');
        uploadCatalog(file, selectedStore)
            .then((res) => {
                setUploadModalOpen(false);
                setModalFile(null);
                return getCatalogUploads(selectedStore).then((r) => {
                    const rows = Array.isArray(r.data) ? r.data : [];
                    setUploads(rows);
                    return { res, rows };
                });
            })
            .then(({ rows }) => {
                const latest = rows[0];
                const stillReading = latest && (latest.status === 'ingesting' || latest.status === 'processing');
                if (stillReading) {
                    setFlowStatus('');
                    setMessage('Reading the file and saving rows. This list updates on its own. Ready to Upload appears when this file is ready.');
                } else if (latest && (latest.status === 'validated' || latest.status === 'pending')) {
                    setFlowStatus('ready to sync');
                    setMessage(catalogFileReadyMessage(latest));
                } else if (latest?.status === 'failed') {
                    setFlowStatus('failed');
                    setMessage(latest.error_summary || 'File processing failed. Check Upload history for the reason.');
                } else {
                    setFlowStatus('ready to sync');
                    setMessage('Catalog uploaded. Use Ready to Upload to create products.');
                }
                getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
            })
            .catch((err) => {
                setFlowStatus('failed');
                setMessage(formatCatalogError(err) || 'Upload failed');
            })
            .finally(() => setUploading(false));
    };

    const toggleMydealDownloadMenu = () => {
        const opening = !mydealDownloadOpen;
        setMydealDownloadOpen(opening);
        if (!opening || !selectedStore) return;
        const storeId = selectedStore;
        setMydealVendors({ storeId, loading: true, list: [], error: '' });
        getMydealTemplateStatus(storeId, { withVendors: true })
            .then((r) => {
                setMydealVendors((prev) => (prev.storeId === storeId
                    ? { storeId, loading: false, list: r?.data?.vendors || [], error: '' }
                    : prev));
            })
            .catch((err) => {
                setMydealVendors((prev) => (prev.storeId === storeId
                    ? { storeId, loading: false, list: [], error: formatCatalogError(err) || 'Could not load vendors' }
                    : prev));
            });
    };

    const handleMydealDownload = (type, vendor = null) => {
        if (!selectedStore) return;
        setMydealDownloading(true);
        setMydealDownloadOpen(false);
        downloadMydealTemplates(selectedStore, type, vendor)
            .then(() => setMessage('Templates downloaded.'))
            .catch((err) => setMessage(formatCatalogError(err) || 'Download failed'))
            .finally(() => setMydealDownloading(false));
    };

    const handleSync = (uploadId = null) => {
        if (!selectedStore) return;
        setSyncing(true);
        setFlowStatus('syncing');
        setSyncingUploadId(uploadId);
        setMessage('Updating your catalog and creating products… After this finishes, use Start Scraping to refresh vendor prices (or your schedule will run it).');
        startProgress();

        const MAX_RETRIES = 3;
        let attempt = 0;

        const runSync = () => {
            attempt++;
            return triggerCatalogSync(selectedStore, false, uploadId, {
                autoScrape: false,
                replaceStoreCatalog: replaceCatalogOnSync,
            })
                .then((res) => {
                const added = res?.data?.added ?? 0;
                const updated = res?.data?.updated ?? 0;
                const replaceDeactivated = res?.data?.replace_deactivated ?? 0;
                const scrape = res?.data?.scrape;
                let scrapeMsg = '';
                if (scrape && !scrape.error && !scrape.skipped) {
                    const ok = scrape.rows_succeeded ?? 0;
                    const proc = scrape.rows_processed ?? 0;
                    scrapeMsg = ` Vendor prices scraped: ${ok}/${proc} row(s).`;
                } else if (scrape?.skipped) {
                    scrapeMsg = ' (Scrape skipped — run “Start Scraping” after a successful sync.)';
                } else if (scrape?.error) {
                    scrapeMsg = ` Scrape warning: ${scrape.error}`;
                }
                finishProgress(true);
                setFlowStatus('success');
                const parts = [];
                if (replaceDeactivated > 0) {
                    parts.push(`${replaceDeactivated} previous listing(s) deactivated (replace catalog)`);
                }
                if (added > 0) parts.push(`${added} new listing(s) added to your store`);
                if (updated > 0) {
                    parts.push(`${updated} listing(s) in your store updated from this file`);
                }
                const summary = parts.length > 0 ? `Sync complete. ${parts.join('; ')}.` : 'Sync complete.';
                setMessage(
                    `${summary}${scrapeMsg} `
                    + 'Counts apply only to this store and your account — not another user’s catalog. '
                    + 'The product list shows active listings for this store. '
                    + 'Use Start Scraping when price columns show “—”.',
                );
                getCatalogUploads(selectedStore).then((r) => setUploads(Array.isArray(r.data) ? r.data : []));
                getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
                setSearch('');
                setDebouncedSearch('');
                setStatusFilter('');
                setCurrentPage(1);
                setCatalogMutationNonce((n) => n + 1);
                })
                .catch((err) => {
                    const isNetErr = !err.response || err.code === 'ERR_NETWORK' || err.message === 'Network Error';
                    if (isNetErr && attempt < MAX_RETRIES) {
                        setMessage(`Connection issue — trying again (${attempt + 1} of ${MAX_RETRIES})… Your sync is still running in the background.`);
                        return new Promise((r) => setTimeout(r, 5000)).then(runSync);
                    }
                    finishProgress(false);
                    if (isNetErr) {
                        setFlowStatus('syncing');
                        setMessage(
                            'Your sync is still running. Refresh this page in a minute to see the latest results.',
                        );
                    } else {
                        setFlowStatus('failed');
                        setMessage(formatCatalogError(err));
                    }
                });
        };

        runSync().finally(() => {
            setSyncing(false);
            setSyncingUploadId(null);
        });
    };

    const handleScrape = (uploadId = null, vendorId = null) => {
        if (!selectedStore) return;
        const storeId = selectedStore;
        const scopedVendor = vendorId
            ? storeVendors.find((v) => String(v.id) === String(vendorId))
            : null;
        const progressKey = progressVendorKey(scopedVendor?.code);
        setScraping(true);
        setScrapingUploadId(uploadId);
        setFlowStatus('scraping');
        setMessage(scopedVendor?.name
            ? `Fetching ${scopedVendor.name} prices and stock…`
            : 'Fetching vendor prices and stock…');
        startProgress();

        const MAX_RETRIES = 1;
        let attempt = 0;

        const finishKickoffAndSyncProgress = (ok, proc, scrapeResponse = null) => {
            finishProgress(true);
            const desktopJobsFromApi = Array.isArray(scrapeResponse?.data?.desktop_jobs)
                ? scrapeResponse.data.desktop_jobs
                : [];
            const hasQueuedDesktop = desktopJobsFromApi.length > 0;

            const applyProgress = (progress, retriesLeft = 0) => {
                if (progress?.store_id && progress.store_id !== storeId) return;
                setScrapeProgress(progress);
                const serverOn = Boolean(progress?.server_celery_scrape?.active);
                if (serverOn) {
                    trackingServerScrapeRef.current = true;
                    setTrackingServerScrape(true);
                } else {
                    trackingServerScrapeRef.current = false;
                    setTrackingServerScrape(false);
                }
                let vendors = getVendorSummaries(progress).filter(isNonLiveVendor);
                if (progressKey) {
                    vendors = vendors.filter((v) => v.code === progressKey);
                } else if (scopedVendor) {
                    vendors = [];
                }
                const pendingVendors = vendors.filter(
                    (v) => vendorSyncPending(v) > 0 || vendorIngestIsRunning(v),
                );
                const shouldTrack = !uploadId && (pendingVendors.length > 0 || hasQueuedDesktop);
                if (shouldTrack && vendors.length === 0 && hasQueuedDesktop && retriesLeft > 0) {
                    return new Promise((resolve) => setTimeout(resolve, 400)).then(() =>
                        getScrapeProgress(storeId).then((p) =>
                            applyProgress(p?.data || null, retriesLeft - 1),
                        ),
                    );
                }
                if (shouldTrack) {
                    setTrackingScrape(true);
                    setFlowStatus('scraping');
                    const parts = pendingVendors.length > 0
                        ? pendingVendors.map((v) => {
                            const lbl = vendorName(v.label || v.code);
                            return `${lbl}: ${v.scraped || 0}/${v.total || 0} populated (${vendorSyncPending(v)} remaining)`;
                        })
                        : desktopJobsFromApi.map((j) =>
                            `${(j.vendor || 'desktop').toUpperCase()}: queued (waiting for your computer)`,
                        );
                    if (serverOn) {
                        setMessage(
                            `${parts.join(' · ')} (your computer) — we are also fetching prices on our servers. Watch the blue bar above.`,
                        );
                    } else {
                        setMessage(
                            `${parts.join(' · ')} — waiting for your computer to finish uploading. This updates as it goes.`,
                        );
                    }
                } else if (serverOn) {
                    setFlowStatus('scraping');
                    setMessage(
                        'We are fetching vendor prices on our servers. You can leave this page; the blue bar and table update as we go.',
                    );
                } else if (hasQueuedDesktop) {
                    setTrackingScrape(true);
                    setFlowStatus('scraping');
                    setMessage(
                        'Desktop scrape job queued — waiting for your HEB runner to pick it up. '
                        + 'Make sure the HEB desktop runner is running on your Windows machine.',
                    );
                } else {
                    setFlowStatus('success');
                    setMessage(
                        `Done. ${ok} of ${proc} product(s) now have the latest vendor price and stock. `
                        + 'If you use a marketplace, updates there may follow shortly.',
                    );
                }
            };

            return getScrapeProgress(storeId)
                .then((p) => applyProgress(p?.data || null, 5))
                .catch(() => {
                    if (hasQueuedDesktop) {
                        setTrackingScrape(true);
                        setFlowStatus('scraping');
                        setMessage(
                            'Desktop scrape job queued — waiting for your HEB runner. '
                            + 'Make sure the HEB desktop runner is running on your Windows machine.',
                        );
                        return;
                    }
                    setFlowStatus('success');
                    setMessage(
                        `Done. ${ok} of ${proc} product(s) now have the latest vendor price and stock. `
                        + 'If you use a marketplace, updates there may follow shortly.',
                    );
                })
                .finally(() => {
                    getCatalogUploads(selectedStore).then((r) => setUploads(Array.isArray(r.data) ? r.data : []));
                    getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
                    if (viewMode === 'products') {
                        refreshProducts();
                    }
                    if (viewMode === 'logs') {
                        refreshActivityLogs().catch(() => {});
                    }
                });
        };

        const runScrape = () => {
            attempt++;
            return triggerCatalogScrape(storeId, false, uploadId, vendorId || null)
                .then((res) => {
                    const ok = res?.data?.rows_succeeded ?? 0;
                    const proc = res?.data?.rows_processed ?? 0;
                    return finishKickoffAndSyncProgress(ok, proc, res);
                })
                .catch((err) => {
                    if (err.response?.status === 409) {
                        finishProgress(false);
                        setFlowStatus('');
                        const d = err.response?.data || {};
                        const detail = typeof d.detail === 'string' ? d.detail : '';
                        setMessage(
                            detail
                                || (d.error === 'catalog_scrape_already_running'
                                    ? 'A vendor scrape is already running for this store. Wait for it to finish or use Stop scraping.'
                                    : formatCatalogError(err)),
                        );
                        setTrackingScrape(false);
                        setTrackingServerScrape(false);
                        trackingScrapeRef.current = false;
                        trackingServerScrapeRef.current = false;
                        return Promise.resolve();
                    }
                    const isNetworkError = !err.response || err.code === 'ERR_NETWORK' || err.message === 'Network Error';
                    const scheduleRetry = () => {
                        setMessage(`Connection issue — trying again (${attempt + 1} of ${MAX_RETRIES})… Your price check is still running in the background.`);
                        return new Promise((resolve) => setTimeout(resolve, 5000)).then(runScrape);
                    };
                    if (isNetworkError && attempt < MAX_RETRIES) {
                        return getScrapeProgress(storeId)
                            .then((p) => {
                                const progress = p?.data || null;
                                if (progress?.store_id && progress.store_id !== storeId) {
                                    return scheduleRetry();
                                }
                                if (progress?.server_celery_scrape?.active) {
                                    setMessage(
                                        'Connection dropped after the server accepted your price check. '
                                        + 'Tracking progress here — avoid clicking Start again to prevent duplicate jobs.',
                                    );
                                    return finishKickoffAndSyncProgress(0, 0);
                                }
                                return scheduleRetry();
                            })
                            .catch(() => scheduleRetry());
                    }
                    finishProgress(false);
                    if (isNetworkError) {
                        setFlowStatus('scraping');
                        setMessage(
                            'Your price check may still be running. Refresh this page in a minute to see updated prices.',
                        );
                    } else {
                        setFlowStatus('failed');
                        setMessage(formatCatalogError(err));
                    }
                    return Promise.resolve();
                });
        };

        runScrape().finally(() => {
            // Keep `scraping` true while tracking desktop or server (Celery) scrape; effects clear it.
            if (!trackingScrapeRef.current && !trackingServerScrapeRef.current) {
                setScraping(false);
                setScrapingUploadId(null);
            }
        });
    };

    // When tracking ends (desktop or server), release the Scrape button.
    useEffect(() => {
        if (!trackingScrape && !trackingServerScrape) {
            setScraping(false);
            setScrapingUploadId(null);
        }
    }, [trackingScrape, trackingServerScrape]);

    // Sync server scrape tracking only for the selected store’s progress payload.
    useEffect(() => {
        if (!selectedStore) {
            setTrackingServerScrape(false);
            trackingServerScrapeRef.current = false;
            return;
        }
        if (!scrapeProgress) {
            setTrackingServerScrape(false);
            trackingServerScrapeRef.current = false;
            return;
        }
        if (scrapeProgress.store_id && scrapeProgress.store_id !== selectedStore) {
            setTrackingServerScrape(false);
            trackingServerScrapeRef.current = false;
            return;
        }
        const active = Boolean(scrapeProgress.server_celery_scrape?.active);
        const wasActive = trackingServerScrapeRef.current;
        setTrackingServerScrape(active);
        trackingServerScrapeRef.current = active;
        if (active && viewMode === 'products' && flowStatus !== 'syncing') {
            setFlowStatus((prev) => (prev === 'scraping' ? prev : 'scraping'));
        }
        if (wasActive && !active && !trackingScrapeRef.current) {
            setFlowStatus((prev) => (prev === 'scraping' ? 'success' : prev));
            setLiveRefreshUntil(Date.now() + 120000);
            if (viewMode === 'products') {
                refreshProducts();
            }
            refreshActivityLogs().catch(() => {});
        }
    }, [scrapeProgress, selectedStore, viewMode, flowStatus]);

    useEffect(() => {
        if (!selectedStore) {
            setTrackingManualPush(false);
            trackingManualPushRef.current = false;
            return;
        }
        if (!pushListingsProgress) {
            if (!manualPushLoading) {
                setTrackingManualPush(false);
                trackingManualPushRef.current = false;
            }
            return;
        }
        if (pushListingsProgress.store_id && pushListingsProgress.store_id !== selectedStore) {
            setTrackingManualPush(false);
            trackingManualPushRef.current = false;
            return;
        }
        const active = Boolean(pushListingsProgress.active);
        const wasActive = trackingManualPushRef.current;
        setTrackingManualPush(active);
        trackingManualPushRef.current = active;
        if (active && viewMode === 'products' && flowStatus !== 'scraping') {
            setFlowStatus((prev) => (prev === 'scraping' ? prev : 'syncing'));
        }
        if (wasActive && !active) {
            setLiveRefreshUntil(Date.now() + 120000);
            if (viewMode === 'products') {
                refreshProducts();
            }
            refreshActivityLogs().catch(() => {});
            getCatalogStores(selectedMarketplace || null)
                .then((r) => setStoreList(Array.isArray(r.data) ? r.data : []))
                .catch(() => {});
        }
    }, [pushListingsProgress, selectedStore, viewMode, flowStatus, manualPushLoading, selectedMarketplace, refreshProducts]);

    const handleStopSync = () => {
        if (!selectedStore || stoppingSync) return;
        setStoppingSync(true);
        setMessage('Stopping marketplace sync…');
        cancelCatalogPushListings(selectedStore)
            .then((res) => {
                const stopped = Boolean(res?.data?.push_listings_stopped);
                if (stopped) {
                    setTrackingManualPush(false);
                    trackingManualPushRef.current = false;
                    setManualPushLoading(false);
                    finishProgress(false);
                    setFlowStatus('');
                    const pushed = Number(res?.data?.pushed || 0);
                    const failed = Number(res?.data?.failed || 0);
                    const skipped = Number(res?.data?.skipped_no_listing || 0);
                    setMessage(
                        `Stop was sent. Sync should wind down in a few seconds `
                        + `(${pushed.toLocaleString()} pushed, ${failed.toLocaleString()} failed, `
                        + `${skipped.toLocaleString()} skipped before stop).`,
                    );
                } else {
                    setMessage(res?.data?.detail || 'Nothing was running to stop.');
                }
                getPushListingsProgress(selectedStore)
                    .then((p) => {
                        const data = p.data || null;
                        if (data?.store_id && data.store_id !== selectedStore) return;
                        setPushListingsProgress(data);
                    })
                    .catch(() => {});
            })
            .catch((err) => {
                setMessage(formatCatalogError(err) || 'Could not stop marketplace sync.');
            })
            .finally(() => {
                setStoppingSync(false);
            });
    };

    // ``vendorId`` stops one vendor's scrape; null stops every running scrape of the store.
    const handleStopScrape = (vendorId = null, vendorName = null) => {
        if (!selectedStore || stoppingScrape) return;
        setStoppingScrape(true);
        const activeVendor = getActiveVendor(getVendorSummaries(scrapeProgress));
        const vendorLabel = vendorName
            || (vendorId ? 'vendor' : null)
            || activeVendor?.label
            || (activeVendor?.code || 'desktop').toUpperCase();
        setMessage(`Stopping the ${vendorLabel} price check…`);
        cancelCatalogScrape(selectedStore, vendorId || null)
            .then((res) => {
                const hebStopped = Array.isArray(res?.data?.cancelled) && res.data.cancelled.length > 0;
                const serverStopped = Boolean(res?.data?.server_scrape_stopped);
                setTrackingScrape(false);
                if (hebStopped && !serverStopped) {
                    setTrackingServerScrape(false);
                    trackingServerScrapeRef.current = false;
                }
                if (serverStopped) {
                    trackingServerScrapeRef.current = true;
                    setTrackingServerScrape(true);
                    const sid = selectedStore;
                    setScrapeProgress((prev) => {
                        if (!prev || (prev.store_id && prev.store_id !== sid)) return prev;
                        const stopped = (run) => !vendorId || String(run.vendor_id || '') === String(vendorId);
                        const runs = serverScrapeRuns(prev).map((run) => (
                            stopped(run) ? { ...run, phase: 'stopping', cancel_requested: true } : run
                        ));
                        const allStopping = runs.length > 0 && runs.every((run) => run.cancel_requested);
                        return {
                            ...prev,
                            server_celery_scrapes: runs,
                            server_celery_scrape: {
                                ...(prev.server_celery_scrape || {}),
                                active: true,
                                phase: allStopping ? 'stopping' : (prev.server_celery_scrape?.phase || 'running'),
                                cancel_requested: allStopping,
                                store_id: sid,
                            },
                        };
                    });
                }
                setFlowStatus(hebStopped || serverStopped ? 'success' : '');
                setMessage(
                    serverStopped
                        ? 'Stop was sent. The item currently being fetched may finish, then remaining stay Pending. It will not restart on its own.'
                        : hebStopped
                            ? 'Stop was sent. Running price checks should wind down in a few seconds.'
                            : (res?.data?.detail || 'Nothing was running to stop.'),
                );
                getScrapeProgress(selectedStore)
                    .then((p) => {
                        const data = p.data || null;
                        if (data?.store_id && data.store_id !== selectedStore) return;
                        setScrapeProgress(data);
                    })
                    .catch(() => {});
            })
            .catch((err) => {
                setMessage(formatCatalogError(err) || 'Could not stop the price check.');
            })
            .finally(() => {
                setStoppingScrape(false);
            });
    };

    const handleExportProducts = () => {
        if (!selectedStore) return;
        let syncStatus;
        if (exportScope === 'failed') syncStatus = 'failed';
        else if (exportScope === 'filter') {
            if (!statusFilter) {
                setMessage('Choose a status in the filter, or switch export scope to “All products”.');
                return;
            }
            syncStatus = statusFilter;
        }
        setExportDownloading(true);
        exportCatalogProducts(selectedStore, { syncStatus })
            .then(() => setMessage('Catalog export downloaded.'))
            .catch((err) => setMessage(formatCatalogError(err) || 'Export failed. Try again.'))
            .finally(() => setExportDownloading(false));
    };

    const handleManualPushListings = (vendorId = null) => {
        if (!selectedStore || manualPushLoading || trackingManualPush) return;
        const scopedVendor = vendorId
            ? storeVendors.find((v) => String(v.id) === String(vendorId))
            : null;
        setManualPushLoading(true);
        setTrackingManualPush(true);
        trackingManualPushRef.current = true;
        setFlowStatus('syncing');
        setMessage(scopedVendor?.name
            ? `Manual sync started for ${scopedVendor.name} — watch the progress bar above your product list.`
            : 'Manual sync started — watch the progress bar above your product list.');
        startProgress();
        triggerCatalogPushListings(selectedStore, false, {
            vendorId: vendorId || null,
            onPoll: () => {
                getPushListingsProgress(selectedStore)
                    .then((res) => {
                        const data = res.data || null;
                        if (data?.store_id && data.store_id !== selectedStore) return;
                        setPushListingsProgress(data);
                    })
                    .catch(() => {});
            },
        })
            .then((res) => {
                const d = res.data || {};
                finishProgress(true);
                if (d.cancelled) {
                    setFlowStatus('');
                    const pushed = d.pushed ?? 0;
                    const failed = d.failed ?? 0;
                    const skipped = d.skipped_no_listing ?? 0;
                    setMessage(
                        `Manual sync stopped: ${pushed.toLocaleString()} pushed, ${failed.toLocaleString()} failed, `
                        + `${skipped.toLocaleString()} skipped before stop.`,
                    );
                    setTrackingManualPush(false);
                    trackingManualPushRef.current = false;
                    if (viewMode === 'products') {
                        refreshProducts();
                    }
                    return;
                }
                setFlowStatus('success');
                const pushed = d.pushed ?? 0;
                const failed = d.failed ?? 0;
                const skipped = d.skipped_no_listing ?? 0;
                setMessage(
                    `Manual sync complete: ${pushed.toLocaleString()} pushed, ${failed.toLocaleString()} failed, `
                    + `${skipped.toLocaleString()} skipped (no listing ID). `
                    + 'Scheduled automatic updates for this store are turned off until you enable them again in store settings.',
                );
                if (viewMode === 'products') {
                    refreshProducts();
                }
                getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
                if (viewMode === 'logs') {
                    refreshActivityLogs().catch(() => {});
                }
            })
            .catch((err) => {
                const d = err.response?.data;
                if (err.response?.status === 409) {
                    finishProgress(false);
                    setFlowStatus('');
                    setMessage(
                        (typeof d?.detail === 'string' && d.detail)
                            || 'A marketplace push is already running for this store. Check Activity — do not start another.',
                    );
                    return;
                }
                if (err.code === 'POLL_TIMEOUT') {
                    finishProgress(false);
                    setFlowStatus('syncing');
                    setMessage(err.message);
                    return;
                }
                finishProgress(false);
                setFlowStatus('failed');
                setMessage(formatCatalogError(err));
            })
            .finally(() => {
                setManualPushLoading(false);
                getPushListingsProgress(selectedStore)
                    .then((res) => setPushListingsProgress(res.data || null))
                    .catch(() => {});
            });
    };

    const handleResetPendingOption = (option) => {
        setResetPendingChoice(option);
        setResetPendingVendorId('');
        setResetPendingModalOpen(true);
    };

    const handleResetAllPendingConfirm = () => {
        if (!selectedStore || !resetPendingChoice) return;
        const scope = resetPendingChoice.scope;
        const vendorId = resetPendingVendorId || null;
        setResetPendingLoading(true);
        resetCatalogListingsPending(selectedStore, scope, vendorId)
            .then((res) => {
                const n = res.data?.listings_reset ?? 0;
                setResetPendingModalOpen(false);
                setFlowStatus('success');
                const scopeHint = scope === 'all'
                    ? 'listing'
                    : scope === 'failed'
                        ? 'failed listing'
                        : scope === 'scraped'
                            ? 'scraped listing'
                            : 'needs-attention listing';
                const vendorHint = res.data?.vendor_name ? ` from ${res.data.vendor_name}` : '';
                setMessage(
                    `${n.toLocaleString()} ${scopeHint}${n === 1 ? '' : 's'}${vendorHint} set to Pending. `
                    + 'Run Start Scraping when you want fresh vendor prices.',
                );
                if (viewMode === 'products') {
                    refreshProducts();
                }
                getScrapeProgress(selectedStore)
                    .then((p) => {
                        const data = p.data || null;
                        if (data?.store_id && data.store_id !== selectedStore) return;
                        setScrapeProgress(data);
                    })
                    .catch(() => {});
                refreshActivityLogs().catch(() => {});
            })
            .catch((err) => {
                setFlowStatus('failed');
                setMessage(formatCatalogError(err) || 'Could not reset listings.');
            })
            .finally(() => setResetPendingLoading(false));
    };

    const handleCriticalActionOption = (opt) => {
        setCriticalChoice(opt);
        setCriticalModalOpen(true);
    };

    const handleCriticalActionConfirm = () => {
        if (!selectedStore || !criticalChoice) return;
        setCriticalLoading(true);
        const trigger = criticalChoice.id === 'failed_zero'
            ? triggerCatalogFailedZero
            : triggerCatalogCriticalZero;
        trigger(selectedStore, false)
            .then((res) => {
                const d = res.data || {};
                setCriticalModalOpen(false);
                setFlowStatus('success');
                if (criticalChoice.id === 'failed_zero') {
                    setMessage(
                        `Failed listings zeroed: ${d.local_zeroed ?? 0} local, `
                        + `${d.marketplace_push_ok ?? 0} marketplace update(s) ok`
                        + `${d.skipped_no_listing ? `, ${d.skipped_no_listing} skipped (no listing id)` : ''}.`,
                    );
                } else {
                    setMessage(
                        `Critical action finished: local stock set to 0; ${d.marketplace_push_ok ?? 0} marketplace update(s) ok. Store and schedule are deactivated.`,
                    );
                    getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
                }
                if (viewMode === 'products') {
                    refreshProducts();
                }
            })
            .catch((err) => {
                setFlowStatus('failed');
                setMessage(formatCatalogError(err) || 'Critical action failed.');
            })
            .finally(() => setCriticalLoading(false));
    };

    const handleSyncFromModal = () => {
        const latest = uploads[0];
        if (latest && ['pending', 'validated'].includes(latest.status)) handleSync(latest.id);
        else handleSync();
    };

    const handleDeleteUpload = (upload) => {
        if (!selectedStore || !upload) return;
        setDeletingUploadId(upload.id);
        deleteCatalogUpload(selectedStore, upload.id)
            .then(() => {
                setDeleteUploadConfirm(null);
                setMessage('Upload and linked products deleted.');
                getCatalogUploads(selectedStore).then((r) => setUploads(Array.isArray(r.data) ? r.data : []));
                getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
                if (selectedStore) {
                    productsFetchGenRef.current += 1;
                    const gen = productsFetchGenRef.current;
                    getProducts(selectedStore, {
                        page: currentPage,
                        pageSize: PRODUCTS_PER_PAGE,
                        q: debouncedSearch,
                        status: statusFilter,
                    })
                        .then((res) => {
                            if (gen !== productsFetchGenRef.current) return;
                            setProducts(Array.isArray(res.data) ? res.data : []);
                            setTotalProductCount(Number.isFinite(res.count) ? res.count : 0);
                        })
                        .catch(() => { /* next navigation will refetch */ });
                }
            })
            .catch((err) => setMessage(formatCatalogError(err) || 'Failed to delete upload'))
            .finally(() => setDeletingUploadId(null));
    };

    const handleDeleteListingUpload = () => {
        const conf = deleteListingUploadConfirm;
        if (!selectedStore || !conf?.upload) return;
        const upload = conf.upload;
        setDeletingListingUploadId(upload.id);
        deleteListingUpload(selectedStore, upload.id, {
            deleteSystem: !!conf.deleteSystem,
            deleteMarketplace: !!conf.deleteMarketplace,
        })
            .then((res) => {
                setDeleteListingUploadConfirm(null);
                const n = res?.data?.listings_deleted ?? 0;
                const mp = res?.data?.marketplace_deleted ?? 0;
                setMessage(
                    `Upload removed. Deleted ${n} listing(s) from the app`
                    + (mp ? ` and ended ${mp} on the marketplace` : '')
                    + '.',
                );
                getListingUploads(selectedStore, { scope: 'history' }).then((r) => setUploads(Array.isArray(r.data) ? r.data : []));
            })
            .catch((err) => setMessage(formatCatalogError(err) || 'Failed to delete upload'))
            .finally(() => setDeletingListingUploadId(null));
    };

    // ``products`` already contains exactly one server page filtered by the
    // active search / status — no client-side slicing is needed. We keep
    // ``filteredProducts`` as an alias so the existing JSX below doesn't
    // need to be rewritten.
    const filteredProducts = products;
    const totalPages = Math.max(
        1,
        Math.ceil(totalProductCount / PRODUCTS_PER_PAGE),
    );
    const safePage = Math.min(Math.max(1, currentPage), totalPages);
    const paginatedProducts = filteredProducts;
    const hasActiveFilters = Boolean(debouncedSearch || statusFilter);

    const latestCatalogUpload = !isManagedStore ? uploads[0] : null;
    const showReadyToUpload = Boolean(
        latestCatalogUpload
        && ['pending', 'validated'].includes(latestCatalogUpload.status)
        && !catalogIngestPending
        && flowStatus === 'ready to sync',
    );

    return (
        <div className="space-y-6">
            <PageHeader
                title="Catalog"
                description="Upload catalogs, scrape vendor prices, and sync listings to your marketplace stores."
            />

            {(flowStatus || message) && flowStatus !== 'syncing' && flowStatus !== 'scraping' && (
                <div
                    className={`rounded-lg overflow-hidden text-sm ${
                        flowStatus === 'failed'
                            ? 'bg-rose-50 dark:bg-rose-900/20 text-rose-700 dark:text-rose-300'
                            : flowStatus === 'success'
                                ? 'bg-emerald-50 dark:bg-emerald-900/20 text-emerald-700 dark:text-emerald-300'
                                : 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300'
                    }`}
                >
                    <div className="flex items-center gap-3 px-4 py-3">
                        <span className="flex-1 min-w-0">{message}</span>
                    </div>
                </div>
            )}

            {/* When a store is selected: toolbar first, then uploads or products */}
            {selectedStore && selectedStoreData && (
                <div className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50/90 dark:bg-slate-800/60 px-4 py-3 shadow-xs">
                    <div className="flex w-full flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                        <div className="flex flex-wrap items-center gap-2 sm:gap-3">
                            <button
                                type="button"
                                onClick={handleBackToStores}
                                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-900 px-3 py-1.5 text-sm font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800 transition"
                            >
                                <ChevronLeft className="h-4 w-4" />
                                All stores
                            </button>
                            <span className="hidden sm:inline text-slate-300 dark:text-slate-600 select-none">|</span>
                            <div className="flex min-w-0 items-center gap-2">
                                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-slate-200 dark:bg-slate-700">
                                    <Store className="h-4 w-4 text-slate-600 dark:text-slate-400" />
                                </div>
                                <div className="min-w-0">
                                    <p className="truncate font-semibold text-slate-900 dark:text-slate-100">{selectedStoreData.name}</p>
                                    <p className="truncate text-xs text-slate-500 dark:text-slate-400">
                                        {selectedStoreData.marketplace_name || '—'}
                                        {selectedStoreData.product_count != null &&
                                            ` · ${formatNumber(selectedStoreData.product_count)} product${selectedStoreData.product_count !== 1 ? 's' : ''}`}
                                        {selectedStoreData.schedule_active === false && (
                                            <span className="text-amber-600 dark:text-amber-400"> · Schedule off</span>
                                        )}
                                    </p>
                                </div>
                            </div>
                        </div>
                        <div className="flex w-full flex-wrap items-center gap-2 lg:w-auto lg:justify-end">
                            <div className="inline-flex w-full rounded-lg border border-slate-200 bg-white p-0.5 dark:border-slate-600 dark:bg-slate-900 sm:w-auto">
                                <button
                                    type="button"
                                    onClick={() => setViewMode('history')}
                                    className={`min-h-10 flex-1 rounded-md px-3 py-1.5 text-xs font-semibold transition sm:min-h-0 sm:flex-none ${
                                        viewMode === 'history'
                                            ? 'bg-accent-500 text-white shadow-xs'
                                            : 'text-slate-600 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'
                                    }`}
                                >
                                    Upload history
                                </button>
                                <button
                                    type="button"
                                    onClick={handleViewProducts}
                                    className={`min-h-10 flex-1 rounded-md px-3 py-1.5 text-xs font-semibold transition sm:min-h-0 sm:flex-none ${
                                        viewMode === 'products'
                                            ? 'bg-accent-500 text-white shadow-xs'
                                            : 'text-slate-600 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'
                                    }`}
                                >
                                    {isManagedStore ? 'Inventory' : 'Products'}
                                </button>
                                {isManagedStore && (
                                    <button
                                        type="button"
                                        onClick={() => setViewMode('created')}
                                        className={`min-h-10 flex-1 rounded-md px-2 py-1.5 text-xs font-semibold transition sm:min-h-0 sm:flex-none sm:px-3 ${
                                            viewMode === 'created'
                                                ? 'bg-accent-500 text-white shadow-xs'
                                                : 'text-slate-600 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'
                                        }`}
                                    >
                                        <span className="sm:hidden">Created</span>
                                        <span className="hidden sm:inline">Created products</span>
                                    </button>
                                )}
                                <button
                                    type="button"
                                    onClick={() => setViewMode('logs')}
                                    className={`min-h-10 flex-1 rounded-md px-3 py-1.5 text-xs font-semibold transition sm:min-h-0 sm:flex-none ${
                                        viewMode === 'logs'
                                            ? 'bg-accent-500 text-white shadow-xs'
                                            : 'text-slate-600 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'
                                    }`}
                                >
                                    Logs
                                </button>
                            </div>
                            {isManagedStore && (
                                <>
                                    <Button
                                        variant="primary"
                                        size="sm"
                                        onClick={() => setCreateListingOpen(true)}
                                    >
                                        <Plus className="h-4 w-4 mr-1.5" />
                                        Create Listing
                                    </Button>
                                    <Button
                                        variant="secondary"
                                        size="sm"
                                        onClick={() => setBulkListingOpen(true)}
                                    >
                                        <Layers className="h-4 w-4 mr-1.5" />
                                        Bulk Listing
                                    </Button>
                                    <Button
                                        variant="secondary"
                                        size="sm"
                                        onClick={() => setMarketplaceLookupOpen(true)}
                                    >
                                        <SearchCheck className="h-4 w-4 mr-1.5" />
                                        Check marketplace
                                    </Button>
                                </>
                            )}
                            <Button
                                variant="secondary"
                                size="sm"
                                onClick={() => setTemporaryOfsOpen(true)}
                                title="Hold SKUs at inventory 0 until a later file removes them"
                            >
                                <CircleOff className="h-4 w-4 mr-1.5" />
                                Temporary OFS
                            </Button>
                            {isMydealStore ? (
                                <>
                                    <Button
                                        variant="primary"
                                        size="sm"
                                        onClick={() => setMydealUploadOpen(true)}
                                        disabled={uploading}
                                    >
                                        <UploadCloud className="h-4 w-4 mr-1.5" />
                                        Upload / replace templates
                                    </Button>
                                    <Button
                                        variant="secondary"
                                        size="sm"
                                        onClick={() => setUploadModalOpen(true)}
                                        disabled={uploading}
                                    >
                                        Upload catalog
                                    </Button>
                                    <div className="relative">
                                        <Button
                                            variant="secondary"
                                            size="sm"
                                            onClick={toggleMydealDownloadMenu}
                                            disabled={mydealDownloading}
                                        >
                                            <Download className="h-4 w-4 mr-1.5" />
                                            Download templates
                                            <ChevronDown className="h-3 w-3 ml-1" />
                                        </Button>
                                        {mydealDownloadOpen && (
                                            <div className="absolute right-0 top-full z-20 mt-1 w-72 max-w-[calc(100vw-2rem)] rounded-xl border border-slate-200 bg-white p-1.5 shadow-dropdown dark:border-slate-700 dark:bg-slate-800">
                                                <div className="px-3 pb-1 pt-1.5 text-xs font-medium text-slate-500 dark:text-slate-400">By vendor</div>
                                                <button type="button" className="block w-full rounded-lg px-3 py-2 text-left text-sm text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-700" onClick={() => handleMydealDownload('by_vendor')}>All vendors, separate files (ZIP)</button>
                                                <div className="max-h-64 overflow-y-auto">
                                                    {mydealVendors.loading && (
                                                        <div className="px-3 py-2 text-xs text-slate-400">Loading vendors…</div>
                                                    )}
                                                    {!mydealVendors.loading && mydealVendors.error && (
                                                        <div className="px-3 py-2 text-xs text-red-500">{mydealVendors.error}</div>
                                                    )}
                                                    {!mydealVendors.loading && !mydealVendors.error && mydealVendors.list.length === 0 && (
                                                        <div className="px-3 py-2 text-xs text-slate-400">No template rows yet.</div>
                                                    )}
                                                    {!mydealVendors.loading && mydealVendors.list.map((v) => (
                                                        <button
                                                            key={v.id}
                                                            type="button"
                                                            className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-sm text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-700"
                                                            onClick={() => handleMydealDownload('both', v.id)}
                                                            title={v.id === 'unmapped' ? 'MyDeal SKUs with no catalog mapping' : `Price and Inventory files for ${v.name}`}
                                                        >
                                                            <span className={`truncate ${v.id === 'unmapped' ? 'italic text-amber-600 dark:text-amber-400' : ''}`}>
                                                                {v.id === 'unmapped' ? 'Unmapped SKUs' : v.name}
                                                            </span>
                                                            <span className="shrink-0 text-[10px] text-slate-400">
                                                                {v.price_rows} price / {v.inventory_rows} inv
                                                            </span>
                                                        </button>
                                                    ))}
                                                </div>
                                            </div>
                                        )}
                                    </div>
                                    <Button
                                        variant="primary"
                                        size="sm"
                                        onClick={() => setMydealMarketplaceOpen(true)}
                                        title="Send the vendor files to the inventory bot laptop, which uploads them to MyDeal"
                                    >
                                        <Send className="h-4 w-4 mr-1.5" />
                                        Upload the file on the Marketplace
                                    </Button>
                                </>
                            ) : !isManagedStore ? (
                                <Button
                                    variant="primary"
                                    size="sm"
                                    onClick={() => setUploadModalOpen(true)}
                                    disabled={uploading}
                                >
                                    <UploadCloud className="h-4 w-4 mr-1.5" />
                                    Upload Catalog
                                </Button>
                            ) : null}
                        </div>
                    </div>
                </div>
            )}

            {/* Created products view (managed stores) */}
            {selectedStore && viewMode === 'created' && (
                <CreatedProductsPanel
                    storeId={selectedStore}
                    marketplaceCode={selectedStoreData?.marketplace_code || selectedStoreData?.marketplace_name}
                    reloadNonce={createdReloadNonce}
                    onMessage={(msg, variant) => {
                        setMessage(msg);
                        setFlowStatus(variant === 'error' ? 'failed' : 'success');
                    }}
                />
            )}

            {/* Inventory management (managed stores — replaces vendor Products tab) */}
            {selectedStore && viewMode === 'products' && isManagedStore && (
                <InventoryManagementPanel
                    storeId={selectedStore}
                    marketplaceCode={selectedStoreData?.marketplace_code || selectedStoreData?.marketplace_name}
                    vendors={storeVendors}
                    reloadNonce={createdReloadNonce}
                    onMessage={handleInventoryMessage}
                />
            )}

            {/* Upload history view (when store selected) */}
            {selectedStore && viewMode === 'history' && (
                <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 overflow-hidden">
                    <div className="border-b border-slate-200 dark:border-slate-700 px-4 py-3">
                        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Upload history</h2>
                        <p className="text-xs text-slate-500 dark:text-slate-400">
                            {isManagedStore
                                ? 'Bulk Create / Mapped / Delete files and single Create / Delete. Edit, publish, and inventory push are under Logs.'
                                : catalogIngestPending
                                    ? 'Reading the file and saving rows. This list updates on its own — you can stay on this page.'
                                    : 'Files uploaded for this store. Use the row menu to scrape, download or delete a file.'}
                        </p>
                    </div>

                    <div className="overflow-x-auto">
                        {uploadsLoading ? (
                            <div className="px-4 py-6">
                                <div className="mb-4 flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
                                    <div>
                                        <p className="text-sm font-medium text-slate-800 dark:text-slate-200">
                                            Loading upload history
                                        </p>
                                        <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                                            Fetching recent uploads for this store…
                                        </p>
                                    </div>
                                    <div className="flex items-center gap-1.5" aria-hidden>
                                        <span className="inline-block h-1.5 w-1.5 rounded-full bg-accent-500/80 animate-pulse" />
                                        <span
                                            className="inline-block h-1.5 w-1.5 rounded-full bg-accent-500/60 animate-pulse"
                                            style={{ animationDelay: '0.2s' }}
                                        />
                                        <span
                                            className="inline-block h-1.5 w-1.5 rounded-full bg-accent-500/40 animate-pulse"
                                            style={{ animationDelay: '0.4s' }}
                                        />
                                    </div>
                                </div>
                                <table className="table-base w-full">
                                    <thead>
                                        <tr>
                                            <th className="whitespace-nowrap">Date</th>
                                            <th className="whitespace-nowrap">User</th>
                                            <th className="w-[100px] whitespace-nowrap">Vendor</th>
                                            <th className="w-[120px] whitespace-nowrap">Marketplace</th>
                                            <th className="w-[60px] text-right whitespace-nowrap">Items</th>
                                            <th className="min-w-[100px] whitespace-nowrap">Reason</th>
                                            <th className="w-[90px] whitespace-nowrap">Status</th>
                                            <th className="w-[80px] text-right whitespace-nowrap">Actions</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {[0, 1, 2, 3, 4].map((i) => (
                                            <tr key={i}>
                                                <td colSpan={8} className="py-2.5">
                                                    <div className="h-3.5 w-full max-w-full rounded bg-slate-200/80 dark:bg-slate-700/80 animate-pulse" />
                                                </td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        ) : uploadsError ? (
                            <div className="flex flex-col items-center justify-center gap-4 px-4 py-14 text-center">
                                <p className="text-sm text-rose-600 dark:text-rose-400 max-w-md">{uploadsError}</p>
                                <Button variant="secondary" size="sm" type="button" onClick={retryUploadHistory}>
                                    <RefreshCw className="h-4 w-4 mr-1.5" />
                                    Try again
                                </Button>
                            </div>
                        ) : uploads.length === 0 ? (
                            <EmptyState
                                icon={FileText}
                                title="No uploads yet"
                                description={
                                    isManagedStore
                                        ? 'Use Bulk Listing or Create Listing above. File uploads and single create/delete show here; other actions are under Logs.'
                                        : 'Upload a catalog file with Upload Catalog in the bar above, then Ready to Upload below when it appears.'
                                }
                                action={
                                    isManagedStore ? (
                                        <Button
                                            variant="primary"
                                            size="sm"
                                            onClick={() => setBulkListingOpen(true)}
                                            disabled={!selectedStore}
                                        >
                                            <Layers className="h-4 w-4 mr-1.5" />
                                            Bulk Listing
                                        </Button>
                                    ) : (
                                        <Button
                                            variant="primary"
                                            size="sm"
                                            onClick={() => selectedStore && setUploadModalOpen(true)}
                                            disabled={!selectedStore || uploading}
                                        >
                                            <UploadCloud className="h-4 w-4 mr-1.5" />
                                            Upload Catalog
                                        </Button>
                                    )
                                }
                            />
                        ) : isManagedStore ? (
                            <table className="table-base">
                                <thead>
                                    <tr>
                                        <th className="whitespace-nowrap">Date</th>
                                        <th className="whitespace-nowrap">User</th>
                                        <th className="whitespace-nowrap">Source</th>
                                        <th className="whitespace-nowrap">Action</th>
                                        <th className="whitespace-nowrap">File</th>
                                        <th className="text-right whitespace-nowrap">OK</th>
                                        <th className="text-right whitespace-nowrap">Errors</th>
                                        <th className="whitespace-nowrap">Status</th>
                                        <th className="w-[80px] text-right whitespace-nowrap">Actions</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {uploads.map((u) => (
                                        <tr key={u.id}>
                                            <td className="text-sm text-slate-600 dark:text-slate-400 whitespace-nowrap align-middle">
                                                {formatDate(u.created_at)}
                                            </td>
                                            <td className="text-sm align-middle">{u.user_name || '—'}</td>
                                            <td className="text-sm capitalize align-middle">{u.source || '—'}</td>
                                            <td className="text-sm capitalize align-middle">{u.action || '—'}</td>
                                            <td className="text-sm text-slate-600 dark:text-slate-400 align-middle max-w-[200px] truncate" title={u.filename}>
                                                {u.filename || '—'}
                                            </td>
                                            <td className="text-right text-sm tabular-nums align-middle">{u.success_rows ?? '—'}</td>
                                            <td className="text-right text-sm tabular-nums align-middle">{u.error_rows ?? '—'}</td>
                                            <td className="align-middle whitespace-nowrap">
                                                <Badge variant={uploadStatusVariant[u.status] || 'warning'}>
                                                    {managedUploadStatusText(u)}
                                                </Badge>
                                            </td>
                                            <td className="text-right align-middle whitespace-nowrap">
                                                <ManagedUploadActionsDropdown
                                                    upload={u}
                                                    storeId={selectedStore}
                                                    deletingId={deletingListingUploadId}
                                                    onExport={(sid, uid, fname) => exportListingUpload(sid, uid, fname).catch((err) => setMessage(formatCatalogError(err) || 'Failed to export upload'))}
                                                    onDownloadErrors={(sid, uid, fname) => downloadListingUploadErrors(sid, uid, fname).catch((err) => setMessage(formatCatalogError(err) || 'Failed to download error file'))}
                                                    onDelete={(upload) => setDeleteListingUploadConfirm({
                                                        upload,
                                                        deleteSystem: true,
                                                        deleteMarketplace: true,
                                                    })}
                                                />
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        ) : (
                            <table className="table-base">
                                <thead>
                                    <tr>
                                        <th className="whitespace-nowrap">Date</th>
                                        <th className="whitespace-nowrap">User</th>
                                        <th className="w-[100px] whitespace-nowrap">Vendor</th>
                                        <th className="w-[120px] whitespace-nowrap">Marketplace</th>
                                        <th className="w-[60px] text-right whitespace-nowrap">Items</th>
                                        <th className="min-w-[100px] whitespace-nowrap">Reason</th>
                                        <th className="w-[90px] whitespace-nowrap">Status</th>
                                        <th className="w-[80px] text-right whitespace-nowrap">Actions</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {uploads.map((u) => (
                                        <tr key={u.id}>
                                            <td className="text-sm text-slate-600 dark:text-slate-400 whitespace-nowrap align-middle">
                                                {formatDate(u.created_at)}
                                            </td>
                                            <td className="text-sm align-middle">
                                                <span className="block truncate" title={u.user_name || undefined}>{u.user_name || '—'}</span>
                                            </td>
                                            <td className="text-sm text-slate-600 dark:text-slate-400 align-middle">
                                                {u.vendor_source || (u.vendor_names && [...new Set(u.vendor_names)].filter(Boolean)[0]) || '—'}
                                            </td>
                                            <td className="text-sm align-middle">
                                                {u.marketplace || '—'}
                                            </td>
                                            <td className="text-right text-sm tabular-nums align-middle whitespace-nowrap">
                                                {u.status === 'ingesting'
                                                    ? (Number(u.processed_rows) > 0
                                                        ? `${Number(u.processed_rows).toLocaleString()}…`
                                                        : 'Reading…')
                                                    : u.status === 'processing' && (u.total_rows ?? 0) > 0
                                                        ? `${u.processed_rows} / ${u.total_rows}`
                                                        : (u.total_rows ?? '—')}
                                            </td>
                                            <td className="text-sm text-slate-600 dark:text-slate-400 align-middle whitespace-nowrap" title={u.reason || undefined}>
                                                {u.reason || '—'}
                                            </td>
                                            <td className="align-middle whitespace-nowrap">
                                                <Badge variant={uploadStatusVariant[u.status] || 'warning'}>
                                                    {uploadStatusLabel[u.status] || u.status}
                                                </Badge>
                                            </td>
                                            <td className="text-right align-middle">
                                                <UploadActionsDropdown
                                                    upload={u}
                                                    storeId={selectedStore}
                                                    syncing={syncing}
                                                    scraping={scraping}
                                                    syncingUploadId={syncingUploadId}
                                                    scrapingUploadId={scrapingUploadId}
                                                    deletingUploadId={deletingUploadId}
                                                    onSync={handleSync}
                                                    onScrape={handleScrape}
                                                    onDelete={setDeleteUploadConfirm}
                                                    onDownload={(sid, uid, fname) => downloadCatalogUploadFile(sid, uid, fname).catch((err) => setMessage(formatCatalogError(err) || 'Failed to download catalog file'))}
                                                    onDownloadErrors={(sid, uid) => downloadCatalogUploadErrors(sid, uid).catch((err) => setMessage(formatCatalogError(err) || 'Failed to download error file'))}
                                                />
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        )}
                    </div>

                    {showReadyToUpload && (
                        <div className="p-4 border-t border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 space-y-2">
                            <p className="text-xs text-slate-500 dark:text-slate-400">
                                Ready to Upload creates listings in your store from your file. Use Start Scraping (or your schedule) when you want vendor prices and stock.
                            </p>
                            <label className="flex items-start gap-2 text-xs text-slate-600 dark:text-slate-400 cursor-pointer">
                                <input
                                    type="checkbox"
                                    className="mt-0.5 rounded border-slate-300"
                                    checked={replaceCatalogOnSync}
                                    onChange={(e) => setReplaceCatalogOnSync(e.target.checked)}
                                    disabled={syncing}
                                />
                                <span>
                                    Replace store catalog — deactivate all current listings in this store before applying the file (use for a full re-import).
                                </span>
                            </label>
                            <Button variant="primary" onClick={handleSyncFromModal} disabled={syncing}>
                                <RefreshCw className={`h-4 w-4 mr-2 ${syncing ? 'animate-spin' : ''}`} />
                                Ready to Upload
                            </Button>
                        </div>
                    )}
                </div>
            )}

            {/* Server-side Celery catalog scrape (Amazon, eBay, …) — inventory-only stores */}
            {catalogProductsReady && viewMode === 'products' && (
                <ServerCeleryScrapeStrip
                    state={scrapeProgress?.server_celery_scrape}
                    runs={serverScrapeRuns(scrapeProgress)}
                    progressStoreId={scrapeProgress?.store_id}
                    selectedStoreId={selectedStore}
                    onStopRun={(vendorId, vendorName) => handleStopScrape(vendorId, vendorName)}
                    stopping={stoppingScrape}
                />
            )}

            {catalogProductsReady && viewMode === 'products' && (
                <ManualSyncProgressStrip
                    state={pushListingsProgress}
                    progressStoreId={pushListingsProgress?.store_id}
                    selectedStoreId={selectedStore}
                    onStopSync={handleStopSync}
                    stopping={stoppingSync}
                />
            )}

            {/* Desktop-runner ingest status strips — one per vendor the store
                uses (HEB, Costco, …). Backend exposes them uniformly under
                ``scrapeProgress.vendors``. */}
            {catalogProductsReady && viewMode === 'products'
                && getVendorSummaries(scrapeProgress).map((vendor) => (
                    <VendorProgressStrip
                        key={vendor.code}
                        vendor={vendor}
                        tracking={trackingScrape}
                        onStopScrape={() => handleStopScrape()}
                        stopping={stoppingScrape}
                        storeId={selectedStore}
                        onFileUploaded={() => {
                            const storeAtUpload = selectedStore;
                            getScrapeProgress(storeAtUpload)
                                .then((res) => {
                                    const data = res.data || null;
                                    if (data?.store_id && data.store_id !== storeAtUpload) return;
                                    setScrapeProgress(data);
                                })
                                .catch(() => { /* the next poll refreshes it */ });
                        }}
                    />
                ))}

            {/* Product table (inventory-only stores) */}
            {catalogProductsReady && viewMode === 'products' && (
                <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 overflow-hidden">
                    <div className="flex flex-col gap-4 p-4 sm:flex-row sm:items-center sm:justify-between border-b border-slate-200 dark:border-slate-700">
                        <div>
                            <h2 className="text-section font-medium text-slate-900 dark:text-slate-100">Product listings</h2>
                            <p className="text-xs text-slate-500 dark:text-slate-400">
                                {productsFetching && products.length === 0
                                    ? 'Loading…'
                                    : productsFetching && products.length > 0
                                        ? 'Updating page…'
                                        : hasActiveFilters
                                            ? `${totalProductCount.toLocaleString()} match${totalProductCount === 1 ? '' : 'es'}`
                                            : `${totalProductCount.toLocaleString()} product${totalProductCount === 1 ? '' : 's'}`}
                            </p>
                        </div>
                        <div className="flex w-full flex-1 flex-col gap-2 lg:flex-row lg:flex-wrap lg:justify-end lg:items-center lg:max-w-none">
                            <div className="flex flex-wrap items-center gap-2">
                                {storeVendors.length > 1 ? (
                                    <VendorScopeMenu
                                        label="Manual sync"
                                        title="Push current price/stock for one vendor, or all vendors, to the marketplace (no new vendor fetch)"
                                        disabled={manualPushLoading || trackingManualPush || scraping || !selectedStore}
                                        icon={RefreshCw}
                                        iconClassName={(manualPushLoading || trackingManualPush) ? 'animate-spin' : ''}
                                        vendors={storeVendors}
                                        onSelect={(vendor) => handleManualPushListings(vendor?.id || null)}
                                    />
                                ) : (
                                    <Button
                                        variant="secondary"
                                        size="sm"
                                        onClick={() => handleManualPushListings(null)}
                                        disabled={manualPushLoading || trackingManualPush || scraping || !selectedStore}
                                        title="Push current price/stock to marketplace for Synced / Scrape rows only (no new vendor fetch)"
                                    >
                                        <RefreshCw className={`h-4 w-4 mr-1.5 ${(manualPushLoading || trackingManualPush) ? 'animate-spin' : ''}`} />
                                        Manual sync
                                    </Button>
                                )}
                                <CriticalActionDropdown
                                    disabled={criticalLoading || !selectedStore}
                                    loading={criticalLoading}
                                    onSelectAction={handleCriticalActionOption}
                                />
                                <ResetPendingDropdown
                                    disabled={
                                        resetPendingLoading
                                        || manualPushLoading
                                        || trackingManualPush
                                        || scraping
                                        || !selectedStore
                                    }
                                    loading={resetPendingLoading}
                                    onSelectScope={handleResetPendingOption}
                                />
                                <div className="flex items-center gap-1.5">
                                    <ThemedSelect
                                        className="rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-2 py-2 text-xs text-slate-900 dark:text-slate-100 max-w-40"
                                        value={exportScope}
                                        onChange={(e) => setExportScope(e.target.value)}
                                        title="What to include in the CSV export"
                                    >
                                        <option value="all">Export: all products</option>
                                        <option value="filter">Export: current filter</option>
                                        <option value="failed">Export: failed only</option>
                                    </ThemedSelect>
                                    <Button
                                        variant="secondary"
                                        size="sm"
                                        onClick={handleExportProducts}
                                        disabled={exportDownloading || !selectedStore}
                                    >
                                        <FileDown className={`h-4 w-4 mr-1.5 ${exportDownloading ? 'opacity-50' : ''}`} />
                                        Export
                                    </Button>
                                </div>
                                {['reverb', 'etsy'].includes(String(selectedStoreData?.marketplace_code || '').toLowerCase()) && (
                                    <Button
                                        variant="secondary"
                                        size="sm"
                                        onClick={() => setAutoBotOpen(true)}
                                        title="Build the price and stock Excel for the Auto Bot, check it, and send it to the laptops"
                                    >
                                        <Bot className="h-4 w-4 mr-1.5" />
                                        Send to Auto Bot
                                    </Button>
                                )}
                            </div>
                            {(() => {
                                const vendorList = getVendorSummaries(scrapeProgress);
                                const activeVendor = getActiveVendor(vendorList);
                                const activeLabel = activeVendor?.label
                                    || (activeVendor?.code || '').toUpperCase();
                                const activeJobStatus = vendorIngestJob(activeVendor)?.status;
                                const isPending = activeJobStatus === 'pending';
                                const isClaimed = activeJobStatus === 'claimed'
                                    && vendorIngestIsRunning(activeVendor);
                                const desktopRunnerBusy = isPending || isClaimed || trackingScrape;
                                const serverStopping = scrapeProgress?.server_celery_scrape?.phase === 'stopping'
                                    || Boolean(scrapeProgress?.server_celery_scrape?.cancel_requested);
                                const isActive = desktopRunnerBusy || trackingServerScrape;
                                // Stop was already sent. Hide it so the page can return to
                                // Start Scraping once the workers go quiet.
                                const stopAlreadySent = serverStopping && !desktopRunnerBusy;
                                const aheadCount = vendorIngestQueue(activeVendor)?.ahead_count || 0;
                                const etaLabel = formatEtaShort(vendorIngestQueue(activeVendor)?.eta_seconds);

                                let label = 'Start Scraping';
                                if (isPending) {
                                    label = aheadCount > 0
                                        ? `Pending — ${aheadCount} ahead${etaLabel ? ` (${etaLabel})` : ''}`
                                        : `Pending — next in line${etaLabel ? ` (${etaLabel})` : ''}`;
                                } else if (trackingScrape && activeVendor) {
                                    label = `Scraping ${activeLabel}… ${activeVendor.scraped || 0}/${activeVendor.total || 0} (${activeVendor.pct || 0}%)`;
                                } else if (isClaimed) {
                                    label = 'Scraping…';
                                } else if (serverStopping) {
                                    label = 'Stopping…';
                                } else if (trackingServerScrape) {
                                    label = 'Fetching prices (website)…';
                                }

                                let titleText;
                                if (isPending) {
                                    titleText = 'Another store is running first. Yours will start on its own when the line is clear.';
                                } else if (desktopRunnerBusy) {
                                    titleText = 'Price check in progress — use Stop Scraping to cancel.';
                                } else if (serverStopping) {
                                    titleText = 'Stop was sent. The current vendor page may finish, then remaining stay Pending.';
                                } else if (trackingServerScrape) {
                                    titleText = 'We are fetching vendor prices on our servers. You can leave this page. Use Stop Scraping to cancel.';
                                } else if (storeVendors.length > 1) {
                                    titleText = 'Choose one vendor, or all vendors, to refresh price and stock.';
                                } else if (vendorList.length > 0) {
                                    const labels = vendorList
                                        .map((v) => vendorName(v.label || v.code))
                                        .join(' / ');
                                    titleText = `Refresh vendor price and stock for all active listings (${labels} uses your computer for part of this).`;
                                } else {
                                    titleText = 'Refresh vendor price and stock for all active listings.';
                                }

                                // A store runs one server scrape per vendor at once: while
                                // vendor scrapes run, the others can still be started. An
                                // all-vendors run covers every vendor, so it blocks the menu.
                                const serverRuns = serverScrapeRuns(scrapeProgress);
                                const allVendorsRunning = serverRuns.some((run) => !run.vendor_id);
                                const runningVendorIds = serverRuns
                                    .filter((run) => run.vendor_id)
                                    .map((run) => String(run.vendor_id));
                                const vendorRunsOnly = serverRuns.length > 0 && !allVendorsRunning;
                                const showVendorMenu = storeVendors.length > 1
                                    && !scraping
                                    && !desktopRunnerBusy
                                    && (!isActive || vendorRunsOnly);
                                const menuDisabledKeys = runningVendorIds.length
                                    ? ['all', ...runningVendorIds]
                                    : [];
                                return (
                                    <>
                                        {showVendorMenu ? (
                                            <VendorScopeMenu
                                                label="Start Scraping"
                                                title={vendorRunsOnly
                                                    ? 'Start another vendor. Vendors already running are greyed out.'
                                                    : titleText}
                                                disabled={scraping || !selectedStore}
                                                icon={RefreshCw}
                                                vendors={storeVendors}
                                                disabledKeys={menuDisabledKeys}
                                                disabledNote="running"
                                                onSelect={(vendor) => handleScrape(null, vendor?.id || null)}
                                            />
                                        ) : (
                                            <Button
                                                variant="secondary"
                                                size="sm"
                                                onClick={() => handleScrape(null)}
                                                disabled={scraping || isActive || !selectedStore}
                                                title={titleText}
                                            >
                                                <RefreshCw className={`h-4 w-4 mr-1.5 ${scraping || isActive ? 'animate-spin' : ''}`} />
                                                {label}
                                            </Button>
                                        )}
                                        {isActive && !stopAlreadySent && (
                                            <Button
                                                variant="secondary"
                                                size="sm"
                                                onClick={() => handleStopScrape()}
                                                disabled={stoppingScrape}
                                                className="border-rose-200 text-rose-700 hover:bg-rose-50 dark:border-rose-900 dark:text-rose-300 dark:hover:bg-rose-950/40"
                                                title={serverRuns.length > 1
                                                    ? 'Stop every running vendor scrape. To stop one vendor, use its Stop button above.'
                                                    : 'Stop the price check. Anything running on your computer or our servers should wind down in a few seconds.'}
                                            >
                                                {stoppingScrape ? 'Stopping…' : (serverRuns.length > 1 ? 'Stop all' : 'Stop Scraping')}
                                            </Button>
                                        )}
                                    </>
                                );
                            })()}
                            <div className="relative flex-1 min-w-48 lg:max-w-xs">
                                <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
                                <input
                                    className="w-full rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 py-2 pl-9 pr-3 text-sm text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:border-accent-500 focus:ring-1 focus:ring-accent-500 outline-hidden"
                                    placeholder="Search SKU, title, vendor…"
                                    value={search}
                                    onChange={(e) => setSearch(e.target.value)}
                                />
                            </div>
                            <ThemedSelect
                                className="rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-3 py-2 text-sm text-slate-900 dark:text-slate-100 focus:border-accent-500 focus:ring-1 focus:ring-accent-500 outline-hidden"
                                value={statusFilter}
                                onChange={(e) => {
                                    setStatusFilter(e.target.value);
                                    setCurrentPage(1);
                                }}
                            >
                                <option value="">All statuses</option>
                                <option value="synced">Synced</option>
                                <option value="scraped">Scrape</option>
                                <option value="needs_attention">Needs attention</option>
                                <option value="pending">Pending</option>
                                <option value="failed">Failed</option>
                            </ThemedSelect>
                        </div>
                    </div>

                    <div className="overflow-x-auto">
                        {productsFetching && products.length === 0 ? (
                            <div className="flex justify-center py-16">
                                <div className="flex flex-col items-center gap-3">
                                    <div className="h-8 w-8 animate-spin rounded-full border-2 border-slate-200 dark:border-slate-700 border-t-accent-500" />
                                    <p className="text-sm text-slate-500 dark:text-slate-400">Loading products…</p>
                                </div>
                            </div>
                        ) : !productsFetching && filteredProducts.length === 0 ? (
                            hasActiveFilters ? (
                                <EmptyState
                                    icon={Search}
                                    title="No matching products"
                                    description="Nothing in this store matches the current search or status. Change the filter or clear the search to see every product."
                                />
                            ) : (
                                <EmptyState
                                    icon={Package}
                                    title="No products"
                                    description="Upload a catalog, use Ready to Upload in upload history, then Start Scraping for vendor data."
                                    action={
                                        <Button variant="secondary" size="sm" onClick={handleBackToHistory}>
                                            View upload history
                                        </Button>
                                    }
                                />
                            )
                        ) : (
                            <div className="relative">
                                <table className="table-base">
                                <thead>
                                    <tr>
                                        <th className="whitespace-nowrap">SKU</th>
                                        <th className="whitespace-nowrap">Title</th>
                                        <th className="w-[90px] whitespace-nowrap">Vendor</th>
                                        <th className="w-[80px] whitespace-nowrap text-center">Vendor URL</th>
                                        <th className="w-[90px] whitespace-nowrap text-right">Vendor price</th>
                                        <th className="w-[80px] whitespace-nowrap text-right">Price</th>
                                        <th className="w-[60px] whitespace-nowrap text-right">Stock</th>
                                        {showFixedColumns && (
                                            <>
                                                <th className="w-[70px] whitespace-nowrap text-right" title="Required when the store uses a fixed pricing tier.">Pack QTY</th>
                                                <th className="w-[70px] whitespace-nowrap text-right" title="Required when the store uses a fixed pricing tier.">Prep Fees</th>
                                                <th className="w-[70px] whitespace-nowrap text-right" title="Required when the store uses a fixed pricing tier.">Shipping</th>
                                            </>
                                        )}
                                        <th className="w-[90px] whitespace-nowrap text-center">Status</th>
                                        <th className="w-[70px] whitespace-nowrap text-right">Margin</th>
                                        <th className="w-[100px] whitespace-nowrap">Last Status</th>
                                        <th className="w-[80px] whitespace-nowrap text-right">Actions</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {paginatedProducts.map((product) => {
                                        const status = product.sync_status || 'pending';
                                        const margin = formatMarginCell(product);
                                        const isFlashing = flashingRowIds.has(product.id);
                                        return (
                                            <tr
                                                key={product.id}
                                                className={isFlashing ? 'catalog-row-flash' : undefined}
                                            >
                                                <td className="align-middle font-mono text-xs text-slate-600 dark:text-slate-400 whitespace-nowrap">
                                                    {product.sku || '—'}
                                                </td>
                                                <td className="align-middle text-sm" title={product.title || undefined}>
                                                    <span className="block truncate font-medium text-slate-900 dark:text-slate-100 max-w-[18rem]">
                                                        {product.title || '—'}
                                                    </span>
                                                </td>
                                                <td className="text-slate-600 dark:text-slate-400 align-middle text-sm">{product.vendor_name || product.vendor || '—'}</td>
                                                <td className="text-center align-middle">
                                                    {product.vendor_url ? (
                                                        <a href={product.vendor_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent-600 dark:text-accent-400 hover:underline text-xs">
                                                            <ExternalLink className="h-3.5 w-3.5" /> Link
                                                        </a>
                                                    ) : (
                                                        '—'
                                                    )}
                                                </td>
                                                <td className="text-right font-mono text-sm align-middle whitespace-nowrap text-slate-600 dark:text-slate-400">
                                                    {formatPrice(product.vendor_price)}
                                                </td>
                                                <td className="text-right font-mono text-sm align-middle whitespace-nowrap">
                                                    {product.sync_status === 'failed' ? (
                                                        <span
                                                            className="text-slate-400 dark:text-slate-500"
                                                            title="Placeholder price. The scrape failed, so this listing is held at stock 0 and the real price returns after a good scrape."
                                                        >
                                                            {formatPrice(product.store_price)}*
                                                        </span>
                                                    ) : formatPrice(product.store_price)}
                                                </td>
                                                <td className="text-right font-mono text-sm align-middle">{product.store_stock ?? '—'}</td>
                                                {showFixedColumns && (
                                                    <>
                                                        <td className="text-right align-middle whitespace-nowrap">
                                                            <EditableNumericCell
                                                                value={product.pack_qty}
                                                                fieldLabel="pack qty"
                                                                onSave={(v) => handleUpdateProductField(product, 'pack_qty', v)}
                                                            />
                                                        </td>
                                                        <td className="text-right align-middle whitespace-nowrap">
                                                            <EditableNumericCell
                                                                value={product.prep_fees}
                                                                fieldLabel="prep fees"
                                                                onSave={(v) => handleUpdateProductField(product, 'prep_fees', v)}
                                                            />
                                                        </td>
                                                        <td className="text-right align-middle whitespace-nowrap">
                                                            <EditableNumericCell
                                                                value={product.shipping_fees}
                                                                fieldLabel="shipping fees"
                                                                onSave={(v) => handleUpdateProductField(product, 'shipping_fees', v)}
                                                            />
                                                        </td>
                                                    </>
                                                )}
                                                <td className="text-center align-middle whitespace-nowrap">
                                                    <Badge
                                                        variant={syncStatusVariant[status] || syncStatusVariant.pending}
                                                        title={
                                                            product.scrape_error && (status === 'failed' || status === 'needs_attention')
                                                                ? `Last scrape error: ${product.scrape_error}`
                                                                : undefined
                                                        }
                                                    >
                                                        {syncStatusLabel[status] || syncStatusLabel.pending}
                                                    </Badge>
                                                </td>
                                                <td className="text-right text-sm text-slate-600 dark:text-slate-400 align-middle whitespace-nowrap">{margin}</td>
                                                <td className="text-slate-500 dark:text-slate-400 text-xs align-middle whitespace-nowrap">{formatLastStatus(product)}</td>
                                                <td className="text-right align-middle">
                                                    {(status === 'needs_attention' || status === 'failed') ? (
                                                        <button
                                                            onClick={() => handleResetSyncStatus(product)}
                                                            disabled={resettingId === product.id}
                                                            title={
                                                                product.scrape_error
                                                                    ? `Reason: ${product.scrape_error}. Click to clear the failure flag, then run Scrape data to retry.`
                                                                    : 'Clear the failure flag, then run Scrape data to retry.'
                                                            }
                                                            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-accent-600 dark:text-accent-400 hover:bg-accent-50 dark:hover:bg-accent-900/20 transition"
                                                        >
                                                            <RotateCcw className={`h-3.5 w-3.5 ${resettingId === product.id ? 'animate-spin' : ''}`} />
                                                            {status === 'failed' ? 'Retry' : 'Resync'}
                                                        </button>
                                                    ) : (
                                                        '—'
                                                    )}
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                            </div>
                        )}
                    </div>

                    {totalProductCount > PRODUCTS_PER_PAGE && (
                        <div className="flex items-center justify-between border-t border-slate-200 dark:border-slate-700 px-4 py-3">
                            <p className="text-sm text-slate-500 dark:text-slate-400">
                                Showing <span className="font-medium text-slate-700 dark:text-slate-300">{totalProductCount === 0 ? 0 : (safePage - 1) * PRODUCTS_PER_PAGE + 1}</span>–<span className="font-medium text-slate-700 dark:text-slate-300">{Math.min(safePage * PRODUCTS_PER_PAGE, totalProductCount)}</span> of{' '}
                                <span className="font-medium text-slate-700 dark:text-slate-300">{totalProductCount.toLocaleString()}</span> products
                            </p>
                            <div className="flex items-center gap-1">
                                <button
                                    type="button"
                                    onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                                    disabled={safePage <= 1 || productsFetching}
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
                                                onClick={() => setCurrentPage(pg)}
                                                disabled={productsFetching}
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
                                    onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
                                    disabled={safePage >= totalPages || productsFetching}
                                    className="rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700 transition disabled:opacity-40 disabled:cursor-not-allowed"
                                >
                                    Next
                                </button>
                            </div>
                        </div>
                    )}
                </div>
            )}

            {selectedStore && viewMode === 'logs' && (
                <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 overflow-hidden">
                    <div className="border-b border-slate-200 dark:border-slate-700 px-4 py-3 flex items-start gap-3">
                        <ScrollText className="h-5 w-5 text-accent-600 dark:text-accent-400 shrink-0 mt-0.5" />
                        <div>
                            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Activity log</h2>
                            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                                {isManagedStore
                                    ? 'Edit, publish, inventory push, scrape, and sync messages. Create/Delete uploads stay under Upload history.'
                                    : 'Scrape and marketplace sync messages from the last 24 hours. Older entries are removed automatically.'}
                            </p>
                        </div>
                    </div>
                    <div className="max-h-[min(70vh,32rem)] overflow-y-auto">
                        {logsLoading ? (
                            <div className="flex justify-center py-16">
                                <div className="h-8 w-8 animate-spin rounded-full border-2 border-slate-200 dark:border-slate-700 border-t-accent-500" />
                            </div>
                        ) : activityLogs.length === 0 ? (
                            <EmptyState
                                icon={ScrollText}
                                title="No activity yet"
                                description={
                                    isManagedStore
                                        ? 'Edit a listing, publish, push inventory, or run scrape/sync — those events appear here.'
                                        : 'Run Start Scraping, Manual sync, or scheduled updates — events will appear here.'
                                }
                            />
                        ) : (
                            <ul className="divide-y divide-slate-100 dark:divide-slate-700/80">
                                {activityLogs.map((log) => (
                                    <li key={log.id} className="px-4 py-3 hover:bg-slate-50/80 dark:hover:bg-slate-800/40">
                                        <div className="flex flex-wrap items-baseline justify-between gap-2">
                                            <span className="text-xs font-mono text-slate-500 dark:text-slate-400">
                                                {formatDate(log.created_at)}
                                            </span>
                                            <span className="text-[10px] uppercase tracking-wide text-slate-400 dark:text-slate-500">
                                                {log.action_type?.replace(/_/g, ' ') || 'event'}
                                            </span>
                                        </div>
                                        <p className="mt-1 text-sm text-slate-800 dark:text-slate-200 leading-snug">
                                            {log.message}
                                        </p>
                                        {log.user_email ? (
                                            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                                                User: {log.user_email}
                                            </p>
                                        ) : null}
                                    </li>
                                ))}
                            </ul>
                        )}
                    </div>
                </div>
            )}

            {/* Store list & marketplace filter — only on All stores; switching stores uses the toolbar All stores button */}
            {!selectedStore && (
            <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-5">
                <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex items-center gap-3">
                        <h2 className="text-section font-medium text-slate-900 dark:text-slate-100">
                            Stores
                        </h2>
                        <Link
                            to="/store-settings"
                            className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700 transition"
                        >
                            <Settings className="h-3.5 w-3.5" />
                            Manage
                        </Link>
                    </div>
                    <Select
                        options={[
                            { value: '', label: 'All marketplaces' },
                            ...marketplaces.map((m) => ({ value: m.id, label: m.name })),
                        ]}
                        value={selectedMarketplace}
                        onChange={(e) => setSelectedMarketplace(e.target.value)}
                        className="min-w-[180px]"
                    />
                </div>

                {loading ? (
                    <p className="py-8 text-center text-sm text-slate-500 dark:text-slate-400">Loading stores…</p>
                ) : storeList.length === 0 ? (
                    <p className="py-8 text-center text-sm text-slate-500 dark:text-slate-400">
                        No stores. Create a store in Store Settings.
                    </p>
                ) : (
                    <div className="mt-4 grid grid-cols-1 gap-2">
                        {storeList.map((s) => (
                            <div
                                key={s.id}
                                className={`group flex w-full items-center justify-between gap-3 rounded-lg border p-4 transition cursor-pointer ${
                                    selectedStore === s.id
                                        ? 'border-accent-500 dark:border-accent-500 bg-accent-50/50 dark:bg-accent-900/20 ring-1 ring-accent-500/20'
                                        : 'border-slate-200 dark:border-slate-700 bg-slate-50/50 dark:bg-slate-800/50 hover:border-slate-300 dark:hover:border-slate-600'
                                }`}
                            >
                                <button
                                    type="button"
                                    onClick={() => {
                                        setSelectedStore(s.id);
                                        setViewMode('products');
                                        setCurrentPage(1);
                                    }}
                                    className="flex min-w-0 flex-1 items-center gap-3 text-left"
                                >
                                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-slate-200 dark:bg-slate-700">
                                        <Store className="h-4 w-4 text-slate-600 dark:text-slate-400" />
                                    </div>
                                    <div className="min-w-0">
                                        <p className="font-medium text-slate-900 dark:text-slate-100 truncate">{s.name}</p>
                                        <p className="text-xs text-slate-500 dark:text-slate-400">
                                            {formatNumber(s.product_count)} product{s.product_count !== 1 ? 's' : ''}
                                            {s.marketplace_name && ` · ${s.marketplace_name}`}
                                            {s.schedule_active === false && (
                                                <span className="text-amber-600 dark:text-amber-400"> · Schedule off</span>
                                            )}
                                        </p>
                                    </div>
                                </button>
                                <button
                                    type="button"
                                    onClick={(e) => {
                                        e.stopPropagation();
                                        setDeleteStoreConfirm(s);
                                    }}
                                    disabled={deletingStoreId === s.id}
                                    className="shrink-0 rounded-md p-2 text-slate-400 lg:opacity-0 focus:opacity-100 lg:group-hover:opacity-100 hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-900/20 dark:hover:text-rose-400 transition"
                                    title="Delete store"
                                >
                                    <Trash2 className="h-4 w-4" />
                                </button>
                            </div>
                        ))}
                    </div>
                )}
            </div>
            )}

            <MydealMarketplaceUploadModal
                open={mydealMarketplaceOpen && !!selectedStore && isMydealStore}
                storeId={selectedStore}
                storeName={selectedStoreData?.name}
                onClose={() => setMydealMarketplaceOpen(false)}
            />

            <MydealUploadModal
                open={mydealUploadOpen && !!selectedStore}
                storeId={selectedStore}
                onClose={() => setMydealUploadOpen(false)}
                onComplete={() => {
                    getCatalogStores(selectedMarketplace || null).then((r) => setStoreList(Array.isArray(r.data) ? r.data : []));
                }}
            />

            <SendToAutoBotModal
                open={autoBotOpen}
                onClose={() => setAutoBotOpen(false)}
                storeId={selectedStore}
                storeName={selectedStoreData?.name || ''}
                vendors={storeVendors}
                pageStatus={statusFilter}
                pageSearch={search.trim()}
            />
            <TemporaryOfsModal
                open={temporaryOfsOpen && !!selectedStore}
                storeId={selectedStore}
                onClose={() => setTemporaryOfsOpen(false)}
                onApplied={(msg) => {
                    setMessage(msg);
                    setFlowStatus('success');
                    setCatalogMutationNonce((n) => n + 1);
                    setCreatedReloadNonce((n) => n + 1);
                }}
            />

            <ListingFormModal
                open={createListingOpen && !!selectedStore}
                storeId={selectedStore}
                marketplaceCode={selectedStoreData?.marketplace_code || selectedStoreData?.marketplace_name}
                onClose={() => setCreateListingOpen(false)}
                onSaved={(listing) => {
                    setMessage(`Listing "${listing?.sku || listing?.external_variant_key || ''}" saved. Publish it from Created products.`);
                    setFlowStatus('success');
                    setCreatedReloadNonce((n) => n + 1);
                    setUploadsReloadNonce((n) => n + 1);
                    setViewMode('created');
                }}
            />

            <BulkListingModal
                open={bulkListingOpen && !!selectedStore}
                storeId={selectedStore}
                marketplaceCode={selectedStoreData?.marketplace_code || selectedStoreData?.marketplace_name}
                onClose={() => setBulkListingOpen(false)}
                onImported={(data) => {
                    setCreatedReloadNonce((n) => n + 1);
                    setUploadsReloadNonce((n) => n + 1);
                    const asyncImport = Boolean(data?.async || data?.status === 'pending');
                    if (asyncImport) {
                        setViewMode('history');
                        setFlowStatus('success');
                        setMessage(
                            data?.message
                            || 'File received. Upload history shows Pending while the file is processed.',
                        );
                        return;
                    }
                    setViewMode('created');
                    const imported = Number(data?.imported) || 0;
                    const failed = (data?.rows || []).filter((r) => !r.valid).length;
                    if (imported > 0 && failed === 0) {
                        setFlowStatus('success');
                        setMessage(
                            `Imported ${imported} of ${data?.total_rows ?? imported} row(s) (${data?.action || 'create'}).`,
                        );
                    }
                }}
            />

            <MarketplaceLookupModal
                open={marketplaceLookupOpen && !!selectedStore}
                storeId={selectedStore}
                storeName={selectedStoreData?.name}
                onClose={() => setMarketplaceLookupOpen(false)}
            />

            <UpdateWithFileModal
                open={uploadModalOpen && !!selectedStore}
                onClose={() => setUploadModalOpen(false)}
                onUpload={handleUpload}
                storeName={selectedStoreData?.name}
                storeMarketplace={selectedStoreData?.marketplace_name}
                storeMarketplaceCode={selectedStoreData?.marketplace_code}
                storeId={selectedStore}
                downloadSample={(action = 'catalog') =>
                    downloadSampleTemplate(
                        selectedStore,
                        resolveMarketplaceTemplateKind(selectedStoreData),
                        action,
                    )
                }
                loading={uploading}
                file={modalFile}
                setFile={setModalFile}
            />

            <ConfirmModal
                open={!!deleteStoreConfirm}
                title="Delete store"
                message={`Delete "${deleteStoreConfirm?.name}"? All products and settings will be removed. This cannot be undone.`}
                confirmLabel="Delete"
                variant="danger"
                loading={deletingStoreId === deleteStoreConfirm?.id}
                onConfirm={() => handleDeleteStore(deleteStoreConfirm)}
                onCancel={() => setDeleteStoreConfirm(null)}
            />
            <ConfirmModal
                open={!!deleteUploadConfirm}
                title="Delete upload"
                message={`Delete this uploaded file? All products and mappings created from it will be removed. This cannot be undone.`}
                confirmLabel="Delete"
                variant="danger"
                loading={deletingUploadId === deleteUploadConfirm?.id}
                onConfirm={() => handleDeleteUpload(deleteUploadConfirm)}
                onCancel={() => setDeleteUploadConfirm(null)}
            />
            <ConfirmModal
                open={!!deleteListingUploadConfirm}
                title="Delete upload"
                message={`Remove "${deleteListingUploadConfirm?.upload?.filename || 'this upload'}" from history, delete matching listings from this app, and end them on the marketplace if present. This cannot be undone.`}
                confirmLabel="Delete"
                variant="danger"
                loading={deletingListingUploadId === deleteListingUploadConfirm?.upload?.id}
                onConfirm={handleDeleteListingUpload}
                onCancel={() => !deletingListingUploadId && setDeleteListingUploadConfirm(null)}
            />
            <ConfirmModal
                open={criticalModalOpen}
                title={criticalChoice?.modalTitle || 'Critical action'}
                message={criticalChoice?.modalMessage || ''}
                confirmLabel={criticalChoice?.confirmLabel || 'Confirm'}
                cancelLabel="Cancel"
                variant="danger"
                requireText={criticalChoice?.id === 'full_critical' ? (selectedStoreData?.name || '') : ''}
                loading={criticalLoading}
                onConfirm={handleCriticalActionConfirm}
                onCancel={() => !criticalLoading && setCriticalModalOpen(false)}
            />
            <ConfirmModal
                open={resetPendingModalOpen}
                title={resetPendingChoice?.modalTitle || 'Reset to Pending'}
                message={resetPendingChoice?.modalMessage || ''}
                confirmLabel="Reset to Pending"
                cancelLabel="Cancel"
                variant="primary"
                loading={resetPendingLoading}
                onConfirm={handleResetAllPendingConfirm}
                onCancel={() => !resetPendingLoading && setResetPendingModalOpen(false)}
            >
                {storeVendors.length > 1 ? (
                    <label className="block space-y-1">
                        <span className="text-xs font-medium text-slate-700 dark:text-slate-300">Vendor</span>
                        <ThemedSelect
                            className="w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                            value={resetPendingVendorId}
                            onChange={(e) => setResetPendingVendorId(e.target.value)}
                            disabled={resetPendingLoading}
                        >
                            <option value="">All vendors</option>
                            {storeVendors.map((v) => (
                                <option key={String(v.id || v.code)} value={String(v.id)}>
                                    {v.name || v.code || 'Vendor'}
                                </option>
                            ))}
                        </ThemedSelect>
                        <span className="block text-xs text-slate-500 dark:text-slate-400">
                            {resetPendingVendorId
                                ? 'Only this vendor\'s listings are reset; other vendors stay as they are.'
                                : 'Listings from every vendor on this store are reset.'}
                        </span>
                    </label>
                ) : null}
            </ConfirmModal>
        </div>
    );
}
