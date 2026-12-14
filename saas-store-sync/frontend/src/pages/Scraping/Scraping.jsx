import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Download, FileSpreadsheet, Loader2, Play, ScanSearch, Square, Table2, Trash2 } from 'lucide-react';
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

function RuleRow({ label, hint, value, onChange }) {
    return (
        <div className="grid gap-2">
            <div>
                <p className="text-sm font-medium text-slate-800 dark:text-slate-100">{label}</p>
                <p className="text-xs text-slate-500 dark:text-slate-400">{hint}</p>
            </div>
            <Select
                label="Comparison"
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
                <div className="grid grid-cols-2 gap-2">
                    <label className="block text-sm text-slate-700 dark:text-slate-300">
                        Min
                        <input
                            type="number"
                            step="any"
                            value={value.min}
                            onChange={(e) => onChange({ ...value, min: e.target.value })}
                            className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                        />
                    </label>
                    <label className="block text-sm text-slate-700 dark:text-slate-300">
                        Max
                        <input
                            type="number"
                            step="any"
                            value={value.max}
                            onChange={(e) => onChange({ ...value, max: e.target.value })}
                            className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                        />
                    </label>
                </div>
            ) : (
                <label className="block text-sm text-slate-700 dark:text-slate-300">
                    Value
                    <input
                        type="number"
                        step="any"
                        disabled={!value.op}
                        value={value.value}
                        onChange={(e) => onChange({ ...value, value: e.target.value })}
                        className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 disabled:opacity-50 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                    />
                </label>
            )}
        </div>
    );
}

export default function Scraping() {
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

    return (
        <div className="flex w-full min-w-0 flex-col gap-6">
            <PageHeader
                title="Scraping"
                description="Upload category or product links for Amazon and eBay. Rules and duplicate removal run before the result file is written. US and AU jobs use separate workers."
            />

            <form onSubmit={onSubmit} className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-700 dark:bg-slate-900">
                <div className="grid gap-4 md:grid-cols-3">
                    <Select
                        label="Marketplace"
                        value={marketplace}
                        onChange={(e) => setMarketplace(e.target.value)}
                        options={marketplaceOptions}
                    />
                    <Select
                        label="What to scrape"
                        value={mode}
                        onChange={(e) => setMode(e.target.value)}
                        options={[
                            { value: 'category', label: 'Category' },
                            { value: 'product', label: 'Product details' },
                        ]}
                    />
                    <label className="block text-sm font-medium text-slate-700 dark:text-slate-300">
                        Delivery zip / postcode
                        <input
                            value={zipCode}
                            onChange={(e) => setZipCode(e.target.value)}
                            placeholder={marketplace.endsWith('_au') ? '2000' : '10001'}
                            maxLength={10}
                            className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm font-normal text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                        />
                    </label>
                </div>
                <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                    Amazon uses this as the delivery location before it reads prices. eBay uses it as the buyer location.
                </p>

                <div className="mt-4 flex flex-col gap-3 sm:flex-row sm:items-center">
                    <div className="block flex-1">
                        <span className="mb-1 block text-sm font-medium text-slate-700 dark:text-slate-300">Upload file</span>
                        <FileDropzone
                            key={fileKey}
                            accept=".csv,.xlsx,.xls"
                            multiple
                            onChange={(e) => setFiles(Array.from(e.target.files || []))}
                            prompt="Drag files here, or click to browse"
                        />
                    </div>
                    <Button
                        type="button"
                        variant="secondary"
                        onClick={() => downloadDiscoveryTemplate(marketplace, mode).catch((err) => {
                            setError(err.response?.data?.detail || 'Could not download the template.');
                        })}
                    >
                        <Download className="mr-2 h-4 w-4" />
                        Template
                    </Button>
                </div>
                <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                    {mode === 'category'
                        ? `Category file: one url column, up to ${(options?.limits?.category || 200).toLocaleString()} links.`
                        : `Product file: a url column, or asin / item_id, up to ${(options?.limits?.product || 100000).toLocaleString()} rows. The same id is scraped once.`}
                    {' '}You can choose more than one file. They run one at a time, in the order you selected.
                    {files.length > 0 ? ` Selected ${files.map((item) => item.name).join(', ')}.` : ''}
                </p>

                {/* Developer-only switch: hidden on the live site. */}
                {import.meta.env.DEV && (
                    <label className="mt-4 flex items-start gap-2 text-sm text-slate-700 dark:text-slate-300">
                        <input
                            type="checkbox"
                            className="mt-1"
                            checked={useSample}
                            onChange={(e) => setUseSample(e.target.checked)}
                        />
                        <span>
                            Use local sample pages. Leave this off. When it is on, the file URLs are ignored and the table shows the fake list (B0SAMPLE01, Steel Cookware Set), not Amazon.
                        </span>
                    </label>
                )}

                <div className="mt-6 space-y-4 border-t border-slate-100 pt-4 dark:border-slate-800">
                    <div>
                        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Rules</h2>
                        <p className="text-xs text-slate-500 dark:text-slate-400">
                            Applied to category cards and to product details. A product must pass every rule. Duplicates are always removed.
                        </p>
                    </div>
                    <div className="grid gap-4 lg:grid-cols-3">
                        <RuleRow label="Rating" hint="Example: under 3.5" value={rating} onChange={setRating} />
                        <RuleRow label="Reviews" hint="Example: under 10" value={reviews} onChange={setReviews} />
                        <RuleRow label="Price" hint="Highest price is “over”" value={price} onChange={setPrice} />
                    </div>
                    <label className="block text-sm font-medium text-slate-800 dark:text-slate-100">
                        Want This Category
                        <span className="mt-0.5 block text-xs font-normal text-slate-500 dark:text-slate-400">
                            Optional. Leave this empty to keep every category.
                        </span>
                        <textarea
                            value={wantCategories}
                            onChange={(e) => setWantCategories(e.target.value)}
                            rows={2}
                            placeholder="Kitchen, Home"
                            className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm font-normal text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
                        />
                    </label>
                </div>

                <div className="mt-6 border-t border-slate-100 pt-4 dark:border-slate-800">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Columns</h2>
                        <div className="flex gap-2">
                            <Button type="button" size="sm" variant="secondary" onClick={() => setColumns(defaultColumns)}>
                                Essentials
                            </Button>
                            <Button type="button" size="sm" variant="secondary" onClick={() => setColumns(availableColumns)}>
                                All columns
                            </Button>
                        </div>
                    </div>
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                        The product id and URL are always in the file. Other columns are the ones you tick.
                    </p>
                    <div className="mt-3 flex flex-wrap gap-2">
                        {availableColumns.map((column) => {
                            const on = columns.includes(column);
                            return (
                                <button
                                    key={column}
                                    type="button"
                                    onClick={() => toggleColumn(column)}
                                    className={`rounded-full border px-3 py-1 text-xs font-medium ${
                                        on
                                            ? 'border-accent-500 bg-accent-50 text-accent-800 dark:bg-accent-900/40 dark:text-accent-200'
                                            : 'border-slate-200 text-slate-600 dark:border-slate-600 dark:text-slate-300'
                                    }`}
                                >
                                    {columnLabel(column)}
                                </button>
                            );
                        })}
                    </div>
                </div>

                {error && <p className="mt-4 text-sm text-rose-600 dark:text-rose-400">{error}</p>}
                {notice && <p className="mt-4 text-sm text-emerald-700 dark:text-emerald-400">{notice}</p>}

                <div className="mt-5">
                    <Button type="submit" disabled={submitting}>
                        {submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Play className="mr-2 h-4 w-4" />}
                        Start scraping
                    </Button>
                </div>
            </form>

            <section className="rounded-xl border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
                <div className="flex items-center justify-between gap-3 border-b border-slate-100 px-5 py-4 dark:border-slate-800">
                    <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Jobs</h2>
                    {jobs.length > 0 && (
                        <Button type="button" size="sm" variant="secondary" onClick={() => setClearOpen(true)}>
                            New data
                        </Button>
                    )}
                </div>
                {jobs.length === 0 ? (
                    <EmptyState
                        icon={ScanSearch}
                        title="No scrapes yet"
                        description="Upload a template, set rules, and start. The result file lists only the products that passed."
                    />
                ) : (
                    <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                        {sortedJobs.map((job) => {
                            const stats = job.stats || {};
                            const hasResults = job.status === 'succeeded' || job.status === 'cancelled' || Number(stats.kept) > 0;
                            const categoryDone = job.mode === 'category' && job.status === 'succeeded';
                            const statItems = [
                                ['Uploaded', stats.input_rows],
                                ['Duplicates', stats.duplicates_removed],
                                ['Removed by rules', stats.removed_by_rules],
                                ['In the file', stats.kept],
                                ...(Number(stats.missed) > 0 ? [['Not returned', stats.missed]] : []),
                            ].filter(([, v]) => v != null);
                            const listingButtons = canBuildListings(job) ? LISTING_TARGETS.map(({ value, label }) => {
                                const item = job.listing_exports?.[value];
                                return { value, label, item, running: exportActive(item), starting: startingExport === `${job.id}:${value}` };
                            }) : [];
                            const downloads = [
                                hasResults && (
                                    <Button key="xlsx" type="button" size="sm" variant="secondary" className="shrink-0 whitespace-nowrap"
                                        onClick={() => downloadDiscoveryResult(job.id, 'xlsx').catch((err) => setError(err.message || 'Could not download the Excel file.'))}>
                                        <Download className="mr-1.5 h-4 w-4" />
                                        Excel
                                    </Button>
                                ),
                                hasResults && (
                                    <Button key="csv" type="button" size="sm" variant="secondary" className="shrink-0 whitespace-nowrap"
                                        onClick={() => downloadDiscoveryResult(job.id, 'csv').catch((err) => setError(err.message || 'Could not download the CSV file.'))}>
                                        <Download className="mr-1.5 h-4 w-4" />
                                        CSV
                                    </Button>
                                ),
                                categoryDone && (
                                    <Button key="ids" type="button" size="sm" variant="secondary" className="shrink-0 whitespace-nowrap"
                                        onClick={() => downloadDiscoveryIds(job.id).catch(() => setError('Could not download the product ids.'))}>
                                        <Download className="mr-1.5 h-4 w-4" />
                                        {String(job.marketplace || '').startsWith('ebay_') ? 'Item ids' : 'ASINs'}
                                    </Button>
                                ),
                                ...listingButtons.filter((b) => b.item?.status === 'succeeded').map((b) => (
                                    <Button key={`file-${b.value}`} type="button" size="sm" variant="secondary" className="shrink-0 whitespace-nowrap"
                                        onClick={() => downloadListingExport(b.item.id, b.value).catch((err) => setError(err.message || `Could not download the ${b.label} file.`))}>
                                        <Download className="mr-1.5 h-4 w-4" />
                                        {b.label} file
                                    </Button>
                                )),
                            ].filter(Boolean);
                            const nextSteps = [
                                categoryDone && (
                                    <Button key="details" type="button" size="sm" className="shrink-0 whitespace-nowrap" disabled={submitting} onClick={() => onContinue(job)}>
                                        <Play className="mr-1.5 h-4 w-4" />
                                        Product details
                                    </Button>
                                ),
                                ...listingButtons.map((b) => (
                                    <Button key={`make-${b.value}`} type="button" size="sm" className="shrink-0 whitespace-nowrap"
                                        disabled={b.running || b.starting} onClick={() => onListings(job, b.value)}>
                                        {b.running || b.starting
                                            ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
                                            : <FileSpreadsheet className="mr-1.5 h-4 w-4" />}
                                        {b.running ? `${b.label} · ${exportProgress(b.item)}` : `Create ${b.label} listings`}
                                    </Button>
                                )),
                            ].filter(Boolean);
                            const divider = <span className="hidden h-6 w-px shrink-0 bg-slate-200 sm:block dark:bg-slate-700" aria-hidden />;
                            return (
                                <li key={job.id} className="px-5 py-4">
                                    <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:gap-8">
                                        <div className="min-w-0 flex-1">
                                            <div className="flex flex-wrap items-center gap-2">
                                                <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                                                    {job.marketplace_label} · {job.mode_label}
                                                </p>
                                                <Badge variant={STATUS_VARIANT[job.status] || 'default'}>{job.status}</Badge>
                                                {job.status === 'queued' && job.queue_position > 0 && (
                                                    <Badge>
                                                        {job.queue_position === 1
                                                            ? 'Waiting · next'
                                                            : `Waiting · ${job.queue_position - 1} ahead`}
                                                    </Badge>
                                                )}
                                                {job.use_sample && <Badge>Sample pages</Badge>}
                                                {job.queue_name && <Badge>{job.queue_name}</Badge>}
                                            </div>
                                            <p className="mt-1 truncate text-xs text-slate-500 dark:text-slate-400" title={job.original_filename || ''}>
                                                <FileSpreadsheet className="mr-1 inline h-3.5 w-3.5 -translate-y-px" aria-hidden />
                                                {job.original_filename || 'Upload'}
                                                {job.zip_code ? ` · zip ${job.zip_code}` : ''}
                                            </p>
                                        </div>
                                        {statItems.length > 0 && (
                                            <dl className="grid shrink-0 grid-cols-3 gap-x-6 gap-y-2 sm:grid-cols-5 lg:w-[30rem]">
                                                {statItems.map(([label, value]) => (
                                                    <div key={label} className="min-w-0">
                                                        <dt className="truncate text-[11px] text-slate-500 dark:text-slate-400">{label}</dt>
                                                        <dd className={`text-sm font-semibold tabular-nums ${label === 'Not returned' ? 'text-amber-600 dark:text-amber-400' : 'text-slate-900 dark:text-slate-100'}`}>
                                                            {Number(value).toLocaleString()}
                                                        </dd>
                                                    </div>
                                                ))}
                                            </dl>
                                        )}
                                    </div>
                                    {job.error_message && (
                                        <p className="mt-3 line-clamp-2 break-all rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:bg-rose-900/20 dark:text-rose-300" title={job.error_message}>
                                            {job.error_message}
                                        </p>
                                    )}
                                    {stats.warning && (
                                        <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-900/20 dark:text-amber-200">{stats.warning}</p>
                                    )}
                                    {LISTING_TARGETS.map(({ value, label }) => {
                                        const item = job.listing_exports?.[value];
                                        if (item?.status === 'failed') {
                                            return (
                                                <p key={value} className="mt-2 text-xs text-rose-600 dark:text-rose-400">
                                                    {label} file: {item.error_message || 'failed.'}
                                                </p>
                                            );
                                        }
                                        const summary = exportSummary(label, item);
                                        return summary ? (
                                            <p key={value} className="mt-2 text-xs text-slate-500 dark:text-slate-400">{summary}</p>
                                        ) : null;
                                    })}
                                    <div className="mt-3 flex flex-wrap items-center gap-2">
                                        <Link
                                            to={`/scraping/${job.id}`}
                                            className="inline-flex shrink-0 items-center whitespace-nowrap rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-900 shadow-card hover:bg-slate-50 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100 dark:shadow-none dark:hover:bg-slate-700"
                                        >
                                            <Table2 className="mr-1.5 h-4 w-4" />
                                            View products
                                        </Link>
                                        {(job.status === 'queued' || job.status === 'running') && (
                                            <Button type="button" size="sm" variant="secondary" className="shrink-0 whitespace-nowrap" disabled={stoppingId === job.id} onClick={() => onStop(job)}>
                                                {stoppingId === job.id
                                                    ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
                                                    : <Square className="mr-1.5 h-4 w-4" />}
                                                Stop
                                            </Button>
                                        )}
                                        {job.status === 'cancelled' && (
                                            <Button type="button" size="sm" className="shrink-0 whitespace-nowrap" disabled={submitting} onClick={() => onResume(job)}>
                                                <Play className="mr-1.5 h-4 w-4" />
                                                Continue
                                            </Button>
                                        )}
                                        {downloads.length > 0 && <>{divider}{downloads}</>}
                                        {nextSteps.length > 0 && <>{divider}{nextSteps}</>}
                                        <button
                                            type="button"
                                            onClick={() => setDeleteTarget(job)}
                                            title="Delete scrape"
                                            aria-label="Delete scrape"
                                            className="ml-auto rounded-lg p-2 text-slate-400 transition hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-900/30 dark:hover:text-rose-400"
                                        >
                                            <Trash2 className="h-4 w-4" />
                                        </button>
                                    </div>
                                </li>
                            );
                        })}
                    </ul>
                )}
            </section>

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
