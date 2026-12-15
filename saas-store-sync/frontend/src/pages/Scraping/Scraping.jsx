import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, Download, FileSpreadsheet, Loader2, Play, ScanSearch, Square, Table2, Trash2 } from 'lucide-react';
import DropdownMenu from '../../components/ui/DropdownMenu';
import Button from '../../components/ui/Button';
import ConfirmModal from '../../components/ui/ConfirmModal';
import Modal from '../../components/ui/Modal';
import Select from '../../components/ui/Select';
import PageHeader from '../../components/design/PageHeader';
import Badge from '../../components/design/Badge';
import EmptyState from '../../components/design/EmptyState';
import {
    cancelDiscoveryJob,
    clearDiscoveryJobs,
    continueDiscoveryJob,
    createDiscoveryJob,
    createListingExport,
    resumeDiscoveryJob,
    deleteDiscoveryJob,
    downloadDiscoveryIds,
    downloadDiscoveryResult,
    downloadDiscoveryTemplate,
    downloadListingExport,
    getDiscoveryJobs,
    getDiscoveryOptions,
} from '../../services/scrapingService';
import FileDropzone from '../../components/ui/FileDropzone';

const EMPTY_CLAUSE = { op: '', value: '', min: '', max: '' };

const ZIP_DEFAULTS = {
    amazon_us: '10001',
    amazon_au: '2000',
    ebay_us: '10001',
    ebay_au: '2000',
};

const LISTING_TARGETS = [
    { value: 'reverb', label: 'Reverb' },
    { value: 'etsy', label: 'Etsy' },
];

const LISTING_MARKETPLACES = ['amazon_us', 'ebay_us'];
// Same values the Etsy listing bot uses when these cells are blank (pounds and inches).
const ETSY_SIZE_DEFAULTS = { item_weight: '0.5', package_length: '6', package_width: '4', package_height: '2' };
const ETSY_SIZE_FIELDS = [
    ['item_weight', 'Weight (lb)'],
    ['package_length', 'Length (in)'],
    ['package_width', 'Width (in)'],
    ['package_height', 'Height (in)'],
];

const MENU_BTN = 'inline-flex h-8 min-w-0 shrink-0 items-center justify-center gap-1 whitespace-nowrap rounded-lg border border-slate-200 bg-white px-1 text-xs font-medium text-slate-800 shadow-card transition hover:bg-slate-50 disabled:opacity-50 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100 dark:shadow-none dark:hover:bg-slate-700';
const PRIMARY_BTN = 'inline-flex h-8 min-w-0 shrink-0 items-center justify-center gap-1 whitespace-nowrap rounded-lg bg-accent-600 px-1 text-xs font-medium text-white shadow-card transition hover:bg-accent-700 disabled:opacity-50';

function canBuildListings(job) {
    return job.mode === 'product'
        && LISTING_MARKETPLACES.includes(job.marketplace)
        && (job.status === 'succeeded' || job.status === 'cancelled')
        && Number(job.stats?.kept) > 0;
}

function exportActive(item) {
    return Boolean(item) && (item.status === 'queued' || item.status === 'running');
}

function exportProgress(item) {
    const stats = item?.stats || {};
    if (stats.images_total) return `${stats.images_done || 0}/${stats.images_total} images`;
    return item?.status === 'queued' ? 'waiting' : 'checking rules';
}

function exportSummary(label, item) {
    if (!item || exportActive(item) || item.status === 'failed') return '';
    const stats = item.stats || {};
    const reasons = Object.entries(stats.skip_reasons || {})
        .slice(0, 4)
        .map(([reason, count]) => `${count} ${reason.toLowerCase()}`)
        .join(', ');
    return `${label}: ${stats.listings ?? 0} listings, ${stats.skipped ?? 0} skipped${reasons ? ` (${reasons})` : ''}`;
}

const STATUS_VARIANT = {
    queued: 'warning',
    running: 'accent',
    succeeded: 'success',
    failed: 'error',
    cancelled: 'default',
};

function columnLabel(column) {
    return column.replace(/_/g, ' ');
}

function rulesPayload(form) {
    const clause = (raw) => {
        if (!raw.op) return { op: '' };
        if (raw.op === 'between') {
            return { op: 'between', min: raw.min === '' ? null : Number(raw.min), max: raw.max === '' ? null : Number(raw.max) };
        }
        return { op: raw.op, value: raw.value === '' ? null : Number(raw.value) };
    };
    const categories = form.wantCategories
        .split(/[\n,;]+/)
        .map((part) => part.trim())
        .filter(Boolean);
    return {
        rating: clause(form.rating),
        reviews: clause(form.reviews),
        price: clause(form.price),
        include_categories: categories,
    };
}

const RULE_INPUT = 'w-full min-w-0 rounded-lg border border-slate-200 bg-white px-1.5 [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none py-2 text-sm text-slate-900 outline-hidden focus:border-accent-500 focus:ring-1 focus:ring-accent-500 disabled:opacity-50 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100';

function RuleRow({ label, hint, value, onChange }) {
    return (
        <div className="grid grid-cols-[minmax(0,1fr)_5.5rem] items-center gap-1.5 @min-[19.5rem]/rules:grid-cols-[3.5rem_minmax(0,1fr)_5.5rem]">
            <span className="col-span-full text-sm text-slate-700 dark:text-slate-300 @min-[19.5rem]/rules:col-span-1" title={hint}>{label}</span>
            <Select
                className="min-w-0 [&_button]:gap-1 [&_button]:px-2 [&_button]:text-[13px]"
                aria-label={`${label} rule`}
                value={value.op}
                onChange={(e) => onChange({ ...value, op: e.target.value })}
                options={[
                    { value: '', label: 'Off' },
                    { value: 'lt', label: 'Remove if under' },
                    { value: 'gt', label: 'Remove if over' },
                    { value: 'between', label: 'Keep only between' },
                ]}
            />
            {value.op === 'between' ? (
                <div className="grid grid-cols-2 gap-1">
                    <input type="number" step="any" placeholder="Min" aria-label={`${label} min`} value={value.min}
                        onChange={(e) => onChange({ ...value, min: e.target.value })} className={RULE_INPUT} />
                    <input type="number" step="any" placeholder="Max" aria-label={`${label} max`} value={value.max}
                        onChange={(e) => onChange({ ...value, max: e.target.value })} className={RULE_INPUT} />
                </div>
            ) : (
                <input type="number" step="any" placeholder={value.op ? 'Value' : '—'} aria-label={`${label} value`} disabled={!value.op}
                    value={value.value} onChange={(e) => onChange({ ...value, value: e.target.value })} className={RULE_INPUT} />
            )}
        </div>
    );
}

export default function Scraping() {
    const [rulesOpen, setRulesOpen] = useState(false);
    const [columnsOpen, setColumnsOpen] = useState(false);
    const [options, setOptions] = useState(null);
    const [jobs, setJobs] = useState([]);
    const [loading, setLoading] = useState(true);
    const [submitting, setSubmitting] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const [files, setFiles] = useState([]);
    const [fileKey, setFileKey] = useState(0);
    const [marketplace, setMarketplace] = useState('amazon_us');
    const [mode, setMode] = useState('category');
    const [zipCode, setZipCode] = useState(ZIP_DEFAULTS.amazon_us);
    const [useSample, setUseSample] = useState(false);
    const [columns, setColumns] = useState([]);
    const [rating, setRating] = useState({ ...EMPTY_CLAUSE });
    const [reviews, setReviews] = useState({ ...EMPTY_CLAUSE });
    const [price, setPrice] = useState({ ...EMPTY_CLAUSE });
    const [wantCategories, setWantCategories] = useState('');
    const [deleteTarget, setDeleteTarget] = useState(null);
    const [deleting, setDeleting] = useState(false);
    const [stoppingId, setStoppingId] = useState('');
    const [clearOpen, setClearOpen] = useState(false);
    const [clearing, setClearing] = useState(false);
    const [startingExport, setStartingExport] = useState('');
    const [listingDialog, setListingDialog] = useState(null); // { job, target }
    const [listingStore, setListingStore] = useState('');
    const [etsySize, setEtsySize] = useState(ETSY_SIZE_DEFAULTS);
    const [jobTab, setJobTab] = useState('all');
    const [openErrors, setOpenErrors] = useState(() => new Set());
    const toggleError = (id) => setOpenErrors((prev) => {
        const next = new Set(prev);
        if (next.has(id)) next.delete(id); else next.add(id);
        return next;
    });

    const availableColumns = options?.columns?.[marketplace]?.[mode] || [];
    const defaultColumns = options?.defaults?.[marketplace]?.[mode] || [];

    useEffect(() => {
        let cancelled = false;
        (async () => {
            try {
                const data = await getDiscoveryOptions();
                if (cancelled) return;
                setOptions(data);
                setColumns(data.defaults?.amazon_us?.category || []);
            } catch (err) {
                if (!cancelled) setError(err.response?.data?.detail || 'Could not load scraping options.');
            } finally {
                if (!cancelled) setLoading(false);
            }
        })();
        return () => {
            cancelled = true;
        };
    }, []);

    // Running and waiting scrapes first, then the rest newest first (the server's order).
    const sortedJobs = useMemo(() => {
        const live = (j) => (j.status === 'running' ? 0 : j.status === 'queued' ? 1 : 2);
        return jobs.map((j, i) => [j, i]).sort((a, b) => live(a[0]) - live(b[0]) || a[1] - b[1]).map(([j]) => j);
    }, [jobs]);

    const refreshJobs = useCallback(async () => {
        const data = await getDiscoveryJobs();
        setJobs(data);
        return data;
    }, []);

    useEffect(() => {
        refreshJobs().catch(() => {});
    }, [refreshJobs]);

    const hasActiveJob = jobs.some((job) => (
        job.status === 'queued'
        || job.status === 'running'
        || Object.values(job.listing_exports || {}).some(exportActive)
    ));
    useEffect(() => {
        if (!hasActiveJob) return undefined;
        const timer = setInterval(() => {
            refreshJobs().catch(() => {});
        }, 3000);
        return () => clearInterval(timer);
    }, [hasActiveJob, refreshJobs]);

    useEffect(() => {
        if (!options) return;
        setColumns(options.defaults?.[marketplace]?.[mode] || []);
    }, [marketplace, mode, options]);

    useEffect(() => {
        setZipCode(ZIP_DEFAULTS[marketplace] || '');
    }, [marketplace]);

    const marketplaceOptions = useMemo(
        () => (options?.marketplaces || []).map((item) => ({
            value: item.value,
            label: `${item.label} · ${item.region} server`,
        })),
        [options],
    );

    const toggleColumn = (column) => {
        setColumns((current) => (
            current.includes(column)
                ? current.filter((item) => item !== column)
                : [...current, column]
        ));
    };

    const formRules = () => rulesPayload({ rating, reviews, price, wantCategories });

    const onSubmit = async (event) => {
        event.preventDefault();
        setError('');
        setNotice('');
        if (files.length === 0) {
            setError('Choose a CSV or XLSX file.');
            return;
        }
        if (!useSample && !/^[A-Za-z0-9]{3,10}$/.test(zipCode.trim())) {
            setError('Enter the delivery zip or postcode, such as 10001 or 2000.');
            return;
        }
        setSubmitting(true);
        const queued = [];
        try {
            for (const item of files) {
                try {
                    await createDiscoveryJob({
                        file: item,
                        marketplace,
                        mode,
                        rules: formRules(),
                        columns,
                        useSample,
                        zipCode: zipCode.trim(),
                    });
                    queued.push(item.name);
                } catch (err) {
                    const detail = err.response?.data?.detail || 'Could not queue this file.';
                    const earlier = queued.length
                        ? ` ${queued.length} ${queued.length === 1 ? 'file was' : 'files were'} already queued.`
                        : '';
                    setError(`${item.name}: ${detail}${earlier}`);
                    break;
                }
            }
            if (queued.length === files.length) {
                setFiles([]);
                setFileKey((value) => value + 1);
            }
            if (queued.length > 0) {
                setNotice(
                    queued.length > 1
                        ? `${queued.length} files queued. They run one at a time, in the order you selected.`
                        : 'File queued. It runs when no other file from this account is already running on that server.',
                );
            }
            await refreshJobs();
        } finally {
            setSubmitting(false);
        }
    };

    const onDelete = async () => {
        if (!deleteTarget) return;
        setDeleting(true);
        setError('');
        try {
            await deleteDiscoveryJob(deleteTarget.id);
            setDeleteTarget(null);
            await refreshJobs();
        } catch (err) {
            setError(err.response?.data?.detail || 'Could not delete that scrape.');
        } finally {
            setDeleting(false);
        }
    };

    const onStop = async (job) => {
        setStoppingId(job.id);
        setError('');
        try {
            await cancelDiscoveryJob(job.id);
            setNotice('Stop requested. Products already collected stay in the list.');
            await refreshJobs();
        } catch (err) {
            setError(err.response?.data?.detail || 'Could not stop that scrape.');
        } finally {
            setStoppingId('');
        }
    };

    const onClear = async () => {
        setClearing(true);
        setError('');
        try {
            await clearDiscoveryJobs();
            setClearOpen(false);
            setFiles([]);
            setFileKey((value) => value + 1);
            setNotice('Previous scrapes were cleared.');
            await refreshJobs();
        } catch (err) {
            setError(err.response?.data?.detail || 'Could not clear scrapes.');
        } finally {
            setClearing(false);
        }
    };

    const onResume = async (job) => {
        setError('');
        setNotice('');
        setSubmitting(true);
        try {
            await resumeDiscoveryJob(job.id);
            setNotice('Scraping will continue from the last saved product.');
            await refreshJobs();
        } catch (err) {
            setError(err.response?.data?.detail || 'Could not continue this scrape.');
        } finally {
            setSubmitting(false);
        }
    };

    const onContinue = async (job) => {
        setError('');
        setNotice('');
        setSubmitting(true);
        try {
            const created = await continueDiscoveryJob(job.id, {
                rules: formRules(),
                columns: options?.defaults?.[job.marketplace]?.product || [],
                useSample,
            });
            const cap = options?.limits?.product || 100000;
            setNotice(
                created.parts > 1
                    ? `Product details split into ${created.parts} jobs of ${cap.toLocaleString()}. They run one at a time.`
                    : 'Product details queued from the category results. Duplicates are removed again.',
            );
            await refreshJobs();
        } catch (err) {
            setError(err.response?.data?.detail || 'Could not start product details.');
        } finally {
            setSubmitting(false);
        }
    };

    const startExport = async (job, target, storeName = '', options = {}) => {
        setError('');
        setNotice('');
        setStartingExport(`${job.id}:${target}`);
        try {
            await createListingExport(job.id, { target, storeName, options });
            setNotice(`${target === 'reverb' ? 'Reverb' : 'Etsy'} file is being built. Images are copied to Bunny first, so this can take a few minutes.`);
            await refreshJobs();
        } catch (err) {
            setError(err.response?.data?.detail || 'Could not start the listing file.');
        } finally {
            setStartingExport('');
        }
    };

    const onListings = (job, target) => {
        setListingDialog({ job, target });
        setListingStore('');
    };

    const onListingConfirm = async () => {
        const dialog = listingDialog;
        setListingDialog(null);
        if (!dialog) return;
        const options = dialog.target === 'etsy' ? etsySize : {};
        await startExport(dialog.job, dialog.target, listingStore.trim(), options);
    };

    if (loading) {
        return <div className="p-8 text-slate-600 dark:text-slate-400">Loading scraping…</div>;
    }

    const jobCounts = {
        all: jobs.length,
        running: jobs.filter((j) => j.status === 'running' || j.status === 'queued').length,
        done: jobs.filter((j) => j.status === 'succeeded').length,
        failed: jobs.filter((j) => j.status === 'failed' || j.status === 'cancelled').length,
    };
    const shownJobs = sortedJobs.filter((j) => (
        jobTab === 'all'
        || (jobTab === 'running' && (j.status === 'running' || j.status === 'queued'))
        || (jobTab === 'done' && j.status === 'succeeded')
        || (jobTab === 'failed' && (j.status === 'failed' || j.status === 'cancelled'))
    ));
    const sectionTitle = (n, text, right = null) => (
        <div className="mb-3 flex items-center justify-between gap-2">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-800 dark:text-slate-100">
                <span className="flex h-5 w-5 items-center justify-center rounded-full bg-accent-50 text-xs text-accent-700 dark:bg-accent-900/40 dark:text-accent-300">{n}</span>
                {text}
            </h3>
            {right}
        </div>
    );
    const rulesOn = [rating, reviews, price].filter((r) => r.op).length + (wantCategories.trim() ? 1 : 0);
    const foldTitle = (n, text, summary, open, setOpen) => (
        <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
            className="-my-1 flex w-full items-center justify-between gap-2 rounded-lg py-1 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500"
        >
            <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-800 dark:text-slate-100">
                <span className="flex h-5 w-5 items-center justify-center rounded-full bg-accent-50 text-xs text-accent-700 dark:bg-accent-900/40 dark:text-accent-300">{n}</span>
                {text}
            </h3>
            <span className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
                {summary}
                <ChevronDown className={`h-4 w-4 transition-transform ${open ? 'rotate-180' : ''}`} />
            </span>
        </button>
    );
    const linkBtn = 'text-xs font-medium text-accent-600 hover:underline dark:text-accent-400';

    return (
        <div className="@container/page flex w-full min-w-0 flex-col gap-5">
            <PageHeader
                title="Scraping"
                description="Upload Amazon or eBay links. Rules and duplicate removal run before export."
                actions={jobs.length > 0 ? (
                    <Button type="button" size="sm" variant="secondary" className="whitespace-nowrap" onClick={() => setClearOpen(true)}>
                        New data
                    </Button>
                ) : null}
            />

            <div className="grid grid-cols-1 items-start gap-5 @min-[80rem]/page:grid-cols-[23.75rem_minmax(0,1fr)]">
                <form onSubmit={onSubmit} className="@container/form min-w-0 wrap-anywhere rounded-xl border border-slate-200 bg-white shadow-card @min-[80rem]/page:sticky @min-[80rem]/page:top-20 @min-[80rem]/page:max-h-[calc(100dvh-6rem)] @min-[80rem]/page:overflow-y-auto dark:border-slate-800 dark:bg-slate-900 dark:shadow-none">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3.5 dark:border-slate-800">
                        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">New scrape</h2>
                        <span className="text-xs text-slate-500 dark:text-slate-400">US and AU use separate workers</span>
                    </div>

                    <div className="grid grid-cols-1 @min-[43rem]/form:grid-cols-2">
                    <div className="border-b border-slate-100 min-w-0 px-4 py-4 dark:border-slate-800 @min-[43rem]/form:border-r">
                        {sectionTitle(1, 'What to scrape')}
                        <div className="space-y-3">
                            <Select
                                label="Marketplace"
                                value={marketplace}
                                onChange={(e) => setMarketplace(e.target.value)}
                                options={marketplaceOptions}
                            />
                            <div className="grid grid-cols-2 gap-1 rounded-lg bg-slate-100 p-1 dark:bg-slate-800" role="radiogroup" aria-label="What to scrape">
                                {[['category', 'Category'], ['product', 'Product details']].map(([value, label]) => (
                                    <button
                                        key={value}
                                        type="button"
                                        role="radio"
                                        aria-checked={mode === value}
                                        onClick={() => setMode(value)}
                                        className={`rounded-md py-1.5 text-sm font-medium transition ${
                                            mode === value
                                                ? 'bg-white text-slate-900 shadow-card dark:bg-slate-700 dark:text-slate-100'
                                                : 'text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200'
                                        }`}
                                    >
                                        {label}
                                    </button>
                                ))}
                            </div>
                            <label className="block text-sm font-medium text-slate-700 dark:text-slate-300">
                                Delivery zip / postcode
                                <input
                                    value={zipCode}
                                    onChange={(e) => setZipCode(e.target.value)}
                                    placeholder={marketplace.endsWith('_au') ? '2000' : '10001'}
                                    maxLength={10}
                                    className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-normal text-slate-900 outline-hidden focus:border-accent-500 focus:ring-1 focus:ring-accent-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                                />
                                <span className="mt-1 block text-xs font-normal text-slate-500 dark:text-slate-400">
                                    Amazon uses this as the delivery location. eBay uses it as the buyer location.
                                </span>
                            </label>
                        </div>
                    </div>

                    <div className="border-b border-slate-100 min-w-0 px-4 py-4 dark:border-slate-800">
                        {sectionTitle(2, 'File', (
                            <button
                                type="button"
                                className={linkBtn}
                                onClick={() => downloadDiscoveryTemplate(marketplace, mode).catch((err) => {
                                    setError(err.response?.data?.detail || 'Could not download the template.');
                                })}
                            >
                                <Download className="mr-1 inline h-3.5 w-3.5 -translate-y-px" />
                                Template
                            </button>
                        ))}
                        <FileDropzone
                            key={fileKey}
                            accept=".csv,.xlsx,.xls"
                            multiple
                            onChange={(e) => setFiles(Array.from(e.target.files || []))}
                            className="[&_.truncate]:whitespace-normal [&_.truncate]:wrap-anywhere"
                            prompt="Drop files or browse"
                        />
                        <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                            {mode === 'category'
                                ? `Category file: one url column, up to ${(options?.limits?.category || 200).toLocaleString()} links.`
                                : `Product file: a url column, or asin / item_id, up to ${(options?.limits?.product || 100000).toLocaleString()} rows. The same id is scraped once.`}
                            {' '}More than one file runs one at a time, in the order you selected.
                        </p>
                    </div>

                    <div className="border-b border-slate-100 min-w-0 px-4 py-4 dark:border-slate-800 @min-[43rem]/form:border-r">
                        {foldTitle(3, 'Rules', <Badge variant={rulesOn ? 'accent' : 'default'}>{rulesOn ? `${rulesOn} on` : 'Off'}</Badge>, rulesOpen, setRulesOpen)}
                        {rulesOpen && (
                        <div className="mt-3">
                        <p className="mb-3 text-xs text-slate-500 dark:text-slate-400">
                            A product must pass every rule. Duplicates are always removed.
                        </p>
                        <div className="@container/rules space-y-2">
                            <RuleRow label="Rating" hint="Example: under 3.5" value={rating} onChange={setRating} />
                            <RuleRow label="Reviews" hint="Example: under 10" value={reviews} onChange={setReviews} />
                            <RuleRow label="Price" hint="Highest price is “over”" value={price} onChange={setPrice} />
                        </div>
                        <label className="mt-3 block text-sm font-medium text-slate-700 dark:text-slate-300">
                            Want this category <span className="font-normal text-slate-500 dark:text-slate-400">(optional)</span>
                            <input
                                value={wantCategories}
                                onChange={(e) => setWantCategories(e.target.value)}
                                placeholder="Kitchen, Home"
                                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-normal text-slate-900 outline-hidden focus:border-accent-500 focus:ring-1 focus:ring-accent-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                            />
                            <span className="mt-1 block text-xs font-normal text-slate-500 dark:text-slate-400">Leave empty to keep every category. Separate names with commas.</span>
                        </label>
                        </div>
                        )}
                    </div>

                    <div className="border-b border-slate-100 min-w-0 px-4 py-4 dark:border-slate-800">
                        {foldTitle(4, 'Columns', <span>{columns.length} of {availableColumns.length}</span>, columnsOpen, setColumnsOpen)}
                        {columnsOpen && (
                        <div className="mt-3">
                            <p className="mb-2 text-xs text-slate-400">
                                <button type="button" className={linkBtn} onClick={() => setColumns(defaultColumns)}>Essentials</button>
                                {' · '}
                                <button type="button" className={linkBtn} onClick={() => setColumns(availableColumns)}>All</button>
                            </p>
                        <div className="flex flex-wrap gap-1.5">
                            {availableColumns.map((column) => {
                                const on = columns.includes(column);
                                return (
                                    <button
                                        key={column}
                                        type="button"
                                        aria-pressed={on}
                                        onClick={() => toggleColumn(column)}
                                        className={`rounded-full border px-2.5 py-1 text-xs font-medium transition ${
                                            on
                                                ? 'border-accent-500 bg-accent-50 text-accent-700 dark:bg-accent-900/30 dark:text-accent-300'
                                                : 'border-slate-200 text-slate-600 hover:border-slate-300 dark:border-slate-600 dark:text-slate-300'
                                        }`}
                                    >
                                        {columnLabel(column)}
                                    </button>
                                );
                            })}
                        </div>
                        <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">The product id and URL are always in the file.</p>
                        </div>
                        )}
                    </div>

                    </div>

                    <div className="min-w-0 rounded-b-xl bg-white px-4 py-3.5 @min-[80rem]/page:sticky @min-[80rem]/page:bottom-0 @min-[80rem]/page:border-t @min-[80rem]/page:border-slate-100 dark:bg-slate-900 @min-[80rem]/page:dark:border-slate-800">
                        {/* Developer-only switch: hidden on the live site. */}
                        {import.meta.env.DEV && (
                            <label className="mb-3 flex items-start gap-2 text-sm text-slate-700 dark:text-slate-300">
                                <input
                                    type="checkbox"
                                    className="mt-1"
                                    checked={useSample}
                                    onChange={(e) => setUseSample(e.target.checked)}
                                />
                                <span>Use local sample pages (fake list, not Amazon).</span>
                            </label>
                        )}
                        {error && <p className="mb-3 text-sm text-rose-600 dark:text-rose-400">{error}</p>}
                        {notice && <p className="mb-3 text-sm text-emerald-700 dark:text-emerald-400">{notice}</p>}
                        <Button type="submit" disabled={submitting} className="w-full justify-center">
                            {submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Play className="mr-2 h-4 w-4" />}
                            Start scraping
                        </Button>
                    </div>
                </form>

                <section className="@container/jobs min-w-0 rounded-xl border border-slate-200 bg-white shadow-card dark:border-slate-800 dark:bg-slate-900 dark:shadow-none">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-2.5 dark:border-slate-800">
                        <div className="flex flex-wrap gap-1" role="tablist" aria-label="Filter jobs">
                            {[['all', 'All'], ['running', 'Running'], ['done', 'Done'], ['failed', 'Failed or stopped']].map(([key, label]) => (
                                <button
                                    key={key}
                                    type="button"
                                    role="tab"
                                    aria-selected={jobTab === key}
                                    onClick={() => setJobTab(key)}
                                    className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-sm font-medium transition focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500 ${
                                        jobTab === key
                                            ? 'bg-accent-50 text-accent-700 dark:bg-accent-900/40 dark:text-accent-300'
                                            : 'text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200'
                                    }`}
                                >
                                    {label}
                                    <span className="rounded-full bg-slate-100 px-1.5 text-xs text-slate-600 dark:bg-slate-700 dark:text-slate-300">{jobCounts[key]}</span>
                                </button>
                            ))}
                        </div>
                        <span className="text-xs text-slate-500 dark:text-slate-400">Running first, then newest</span>
                    </div>
                    {shownJobs.length === 0 ? (
                        <EmptyState
                            icon={ScanSearch}
                            title={jobs.length === 0 ? 'No scrapes yet' : 'No jobs in this tab'}
                            description={jobs.length === 0 ? 'Upload a template, set rules, and start. The result file lists only the products that passed.' : 'Choose another tab to see the other jobs.'}
                        />
                    ) : (
                        <div>
                            <table className="w-full table-fixed text-left text-sm @max-[43rem]/jobs:block">
                                <colgroup className="@max-[43rem]/jobs:hidden">
                                    <col />
                                    <col className="w-[6.5rem]" />
                                    <col className="w-48" />
                                    <col className="w-48 @min-[50rem]/jobs:w-[18rem] @min-[55rem]/jobs:w-[22rem] @min-[60rem]/jobs:w-[26rem]" />
                                </colgroup>
                                <thead className="@max-[43rem]/jobs:hidden bg-slate-50 text-xs font-medium text-slate-500 dark:bg-slate-800/60 dark:text-slate-400">
                                    <tr>
                                        <th className="px-2 py-2.5 font-medium @min-[58rem]/jobs:px-3">Job</th>
                                        <th className="px-2 py-2.5 font-medium">Status</th>
                                        <th className="px-2 py-2.5 font-medium">Results</th>
                                        <th className="px-4 py-2.5 text-right font-medium">Actions</th>
                                    </tr>
                                </thead>
                                <tbody className="@max-[43rem]/jobs:block">
                                    {shownJobs.map((job) => {
                                        const stats = job.stats || {};
                                        const hasResults = job.status === 'succeeded' || job.status === 'cancelled' || Number(stats.kept) > 0;
                                        const categoryDone = job.mode === 'category' && job.status === 'succeeded';
                                        const listingItems = canBuildListings(job) ? LISTING_TARGETS.map(({ value, label }) => {
                                            const item = job.listing_exports?.[value];
                                            return { value, label, item, busy: exportActive(item) || startingExport === `${job.id}:${value}` };
                                        }) : [];
                                        const downloads = [
                                            hasResults && { label: 'Excel', icon: <Download className="h-4 w-4" />, onClick: () => downloadDiscoveryResult(job.id, 'xlsx').catch((err) => setError(err.message || 'Could not download the Excel file.')) },
                                            hasResults && { label: 'CSV', icon: <Download className="h-4 w-4" />, onClick: () => downloadDiscoveryResult(job.id, 'csv').catch((err) => setError(err.message || 'Could not download the CSV file.')) },
                                            categoryDone && { label: String(job.marketplace || '').startsWith('ebay_') ? 'Item ids' : 'ASINs', icon: <Download className="h-4 w-4" />, onClick: () => downloadDiscoveryIds(job.id).catch(() => setError('Could not download the product ids.')) },
                                            ...listingItems.filter((b) => b.item?.status === 'succeeded').map((b) => ({
                                                label: `${b.label} file`,
                                                icon: <FileSpreadsheet className="h-4 w-4" />,
                                                onClick: () => downloadListingExport(b.item.id, b.value).catch((err) => setError(err.message || `Could not download the ${b.label} file.`)),
                                            })),
                                        ].filter(Boolean);
                                        const nextSteps = [
                                            job.status === 'cancelled' && { label: 'Continue', icon: <Play className="h-4 w-4" />, disabled: submitting, onClick: () => onResume(job) },
                                            categoryDone && { label: 'Product details', icon: <Play className="h-4 w-4" />, disabled: submitting, onClick: () => onContinue(job) },
                                            ...listingItems.map((b) => ({
                                                label: b.busy ? `${b.label} · ${exportProgress(b.item)}` : `Create ${b.label} listings`,
                                                icon: b.busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileSpreadsheet className="h-4 w-4" />,
                                                disabled: b.busy,
                                                onClick: () => onListings(job, b.value),
                                            })),
                                        ].filter(Boolean);
                                        const live = job.status === 'queued' || job.status === 'running';
                                        const notes = LISTING_TARGETS.map(({ value, label }) => {
                                            const item = job.listing_exports?.[value];
                                            if (item?.status === 'failed') return { key: value, bad: true, text: `${label} file: ${item.error_message || 'failed.'}` };
                                            const summary = exportSummary(label, item);
                                            return summary ? { key: value, text: summary } : null;
                                        }).filter(Boolean);
                                        const jobTitle = `${job.marketplace_label} · ${job.mode_label}`;
                                        const metadata = [
                                            job.original_filename || 'Upload',
                                            job.zip_code && `zip ${job.zip_code}`,
                                            job.queue_name,
                                            job.use_sample && 'sample pages',
                                        ].filter(Boolean).join(' · ');
                                        const errOpen = openErrors.has(job.id);
                                        return (
                                            <tr key={job.id} className="border-t border-slate-100 align-middle transition-colors hover:bg-slate-50/60 dark:border-slate-800 dark:hover:bg-slate-800/30 @min-[43rem]/jobs:h-[5.75rem] @max-[43rem]/jobs:grid @max-[43rem]/jobs:grid-cols-[minmax(0,1fr)_11.25rem]">
                                                <td className="min-w-0 wrap-anywhere px-2 py-2 @min-[58rem]/jobs:px-3 @max-[43rem]/jobs:col-span-full">
                                                    <p className="font-semibold text-slate-900 dark:text-slate-100 @max-[58rem]/jobs:text-[13px]">{jobTitle}</p>
                                                    <p className="mt-0.5 truncate text-xs text-slate-500 dark:text-slate-400" title={metadata}>{metadata}</p>
                                                    {live && (
                                                        <div className="mt-1.5 h-1 w-full max-w-[14rem] overflow-hidden rounded-full bg-slate-200 dark:bg-slate-700" role="progressbar" aria-label="Scraping in progress">
                                                            <div className="h-full w-2/5 animate-pulse rounded-full bg-accent-500" />
                                                        </div>
                                                    )}
                                                    {job.error_message && (
                                                        <div className={`mt-1 flex items-baseline gap-2 rounded-lg px-2 py-0.5 text-xs ${job.status === 'cancelled'
                                                            ? 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                                                            : 'bg-rose-50 text-rose-700 dark:bg-rose-900/20 dark:text-rose-300'}`}>
                                                            <span className={`min-w-0 flex-1 ${errOpen ? 'break-all' : 'truncate'}`} title={errOpen ? undefined : job.error_message}>{job.error_message}</span>
                                                            <button type="button" aria-expanded={errOpen} className="shrink-0 font-medium hover:underline" onClick={() => toggleError(job.id)}>
                                                                {errOpen ? 'Hide' : 'Show'}
                                                            </button>
                                                        </div>
                                                    )}
                                                    {stats.warning && <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">{stats.warning}</p>}
                                                    {notes.map((n) => (
                                                        <p key={n.key} title={n.text} className={`mt-0.5 text-xs @min-[43rem]/jobs:truncate ${n.bad ? 'text-rose-600 dark:text-rose-400' : 'text-slate-500 dark:text-slate-400'}`}>{n.text}</p>
                                                    ))}
                                                </td>
                                                <td className="px-2 py-2 @max-[43rem]/jobs:pl-3">
                                                    <Badge variant={STATUS_VARIANT[job.status] || 'default'}>
                                                        {live && <span className="mr-1.5 inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-current" aria-hidden="true" />}
                                                        {job.status}
                                                    </Badge>
                                                    {job.status === 'queued' && job.queue_position > 0 && (
                                                        <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                                                            {job.queue_position === 1 ? 'Next in line' : `${job.queue_position - 1} ahead`}
                                                        </p>
                                                    )}
                                                </td>
                                                <td className="px-2 py-2 whitespace-nowrap tabular-nums">
                                                    {stats.kept == null && stats.input_rows == null ? (
                                                        <span className="text-slate-400">—</span>
                                                    ) : (
                                                        <>
                                                            <p>
                                                                <span className="text-base font-semibold text-slate-900 dark:text-slate-100">{Number(stats.kept ?? 0).toLocaleString()}</span>
                                                                <span className="ml-1 text-xs text-slate-500 dark:text-slate-400">in the file</span>
                                                            </p>
                                                            <div className="mt-0.5 text-xs leading-4 text-slate-500 dark:text-slate-400">
                                                                {Number(stats.input_rows) > 0 && <p>of {Number(stats.input_rows).toLocaleString()} uploaded</p>}
                                                                {Number(stats.duplicates_removed) > 0 && <p>{Number(stats.duplicates_removed).toLocaleString()} duplicates removed</p>}
                                                                {Number(stats.removed_by_rules) > 0 && <p>{Number(stats.removed_by_rules).toLocaleString()} removed by rules</p>}
                                                                {Number(stats.missed) > 0 && (
                                                                    <p className="text-amber-600 dark:text-amber-400">{Number(stats.missed).toLocaleString()} not returned</p>
                                                                )}
                                                            </div>
                                                        </>
                                                    )}
                                                </td>
                                                <td className="px-3 py-2 @max-[43rem]/jobs:col-span-full">
                                                    <div className="grid grid-cols-[2rem_2.75rem_3rem_2rem] items-center justify-end gap-1 @max-[43rem]/jobs:grid-cols-[4rem_2.75rem_6.75rem_2rem] @min-[50rem]/jobs:grid-cols-[4rem_2.75rem_6.75rem_2rem] @min-[55rem]/jobs:grid-cols-[4rem_7rem_6.75rem_2rem] @min-[60rem]/jobs:grid-cols-[7.75rem_7rem_6.75rem_2rem]">
                                                        <Link to={`/scraping/${job.id}`} className={MENU_BTN} title="View products" aria-label="View products">
                                                            <Table2 className="h-3.5 w-3.5" />
                                                            <span className="hidden @max-[43rem]/jobs:inline @min-[50rem]/jobs:inline">View<span className="hidden @min-[60rem]/jobs:inline"> products</span></span>
                                                        </Link>
                                                        {downloads.length > 0 ? (
                                                            <DropdownMenu
                                                                items={downloads}
                                                                title="Download" aria-label="Download"
                                                                minWidth={170}
                                                                triggerClassName={`${MENU_BTN} w-full`}
                                                                trigger={<><Download className="h-3.5 w-3.5" /><span className="hidden @min-[55rem]/jobs:inline">Download</span><ChevronDown className="h-3.5 w-3.5 opacity-70" /></>}
                                                            />
                                                        ) : <span />}
                                                        {live ? (
                                                            <button type="button" className={MENU_BTN} title="Stop" aria-label="Stop" disabled={stoppingId === job.id} onClick={() => onStop(job)}>
                                                                {stoppingId === job.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Square className="h-3.5 w-3.5" />}
                                                                <span className="hidden @max-[43rem]/jobs:inline @min-[50rem]/jobs:inline">Stop</span>
                                                            </button>
                                                        ) : nextSteps.length === 1 ? (
                                                            <button type="button" className={PRIMARY_BTN} aria-label={nextSteps[0].label} disabled={nextSteps[0].disabled} onClick={nextSteps[0].onClick} title={nextSteps[0].label}>
                                                                <Play className="h-3.5 w-3.5 @max-[43rem]/jobs:hidden @min-[50rem]/jobs:hidden" />
                                                                <span className="hidden @max-[43rem]/jobs:inline @min-[50rem]/jobs:inline">{nextSteps[0].label}</span>
                                                            </button>
                                                        ) : nextSteps.length > 1 ? (
                                                            <DropdownMenu
                                                                items={nextSteps}
                                                                title="Next step" aria-label="Next step"
                                                                minWidth={220}
                                                                triggerClassName={`${PRIMARY_BTN} w-full`}
                                                                trigger={<><Play className="h-3.5 w-3.5 @max-[43rem]/jobs:hidden @min-[50rem]/jobs:hidden" /><span className="hidden @max-[43rem]/jobs:inline @min-[50rem]/jobs:inline">Next step</span><ChevronDown className="h-3.5 w-3.5 opacity-80" /></>}
                                                            />
                                                        ) : <span />}
                                                        <button
                                                            type="button"
                                                            onClick={() => setDeleteTarget(job)}
                                                            title="Delete scrape"
                                                            aria-label="Delete scrape"
                                                            className="flex h-8 w-8 items-center justify-center rounded-lg text-slate-400 transition hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-900/30 dark:hover:text-rose-400"
                                                        >
                                                            <Trash2 className="h-4 w-4" />
                                                        </button>
                                                    </div>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    )}
                </section>
            </div>

            <ConfirmModal
                open={Boolean(deleteTarget)}
                title="Delete scrape"
                message="Remove this job from the history and delete its result file."
                confirmLabel="Delete"
                loading={deleting}
                onClose={() => setDeleteTarget(null)}
                onConfirm={onDelete}
            />
            <Modal
                open={Boolean(listingDialog)}
                onClose={() => setListingDialog(null)}
                title={`Create ${listingDialog?.target === 'etsy' ? 'Etsy' : 'Reverb'} listings`}
            >
                <div className="space-y-4">
                    <div>
                        <label htmlFor="listing-store" className="mb-1 block text-sm font-medium text-slate-700 dark:text-slate-300">
                            Store name
                        </label>
                        <input
                            id="listing-store"
                            type="text"
                            value={listingStore}
                            onChange={(e) => setListingStore(e.target.value)}
                            placeholder="e.g. IQ"
                            autoComplete="off"
                            className="block w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 shadow-xs outline-hidden focus:border-accent-500 focus:ring-1 focus:ring-accent-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                        />
                        <p className="mt-1.5 text-xs text-slate-500 dark:text-slate-400">
                            Type the store exactly as it is named on the laptop (for example IQ or AMH). It goes in the file's store_name column, which the listing bot and the Auto Bot page need. Leave it empty only if you will type it in the file yourself.
                        </p>
                    </div>
                    {listingDialog?.target === 'etsy' && (
                        <div>
                            <span className="mb-1 block text-sm font-medium text-slate-700 dark:text-slate-300">Item weight and package size</span>
                            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                                {ETSY_SIZE_FIELDS.map(([key, label]) => (
                                    <label key={key} className="block text-xs text-slate-500 dark:text-slate-400">
                                        {label}
                                        <input
                                            type="number"
                                            min="0"
                                            step="0.1"
                                            value={etsySize[key]}
                                            onChange={(e) => setEtsySize((prev) => ({ ...prev, [key]: e.target.value }))}
                                            className="mt-1 block w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-900 outline-hidden focus:border-accent-500 focus:ring-1 focus:ring-accent-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                                        />
                                    </label>
                                ))}
                            </div>
                            <p className="mt-1.5 text-xs text-slate-500 dark:text-slate-400">
                                Used for every product (the scrape has no weight or size). Edit single rows in the file if a product differs.
                            </p>
                        </div>
                    )}
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                        Products that break the {listingDialog?.target === 'etsy' ? 'Etsy' : 'Reverb'} policy are left out and listed on the Skipped sheet. SKU{listingDialog?.target === 'etsy' ? '' : ' and UPC'} stay empty for you to fill. Images are copied to Bunny CDN.
                    </p>
                    <div className="flex justify-end gap-2">
                        <Button type="button" variant="secondary" onClick={() => setListingDialog(null)}>Cancel</Button>
                        <Button type="button" onClick={onListingConfirm}>
                            <FileSpreadsheet className="mr-2 h-4 w-4" />
                            Create file
                        </Button>
                    </div>
                </div>
            </Modal>
            <ConfirmModal
                open={clearOpen}
                title="Start with new data"
                message="This deletes every scrape in the list, including results already collected. A running scrape is stopped first."
                confirmLabel="Clear scrapes"
                loading={clearing}
                onClose={() => setClearOpen(false)}
                onConfirm={onClear}
            />
        </div>
    );
}
