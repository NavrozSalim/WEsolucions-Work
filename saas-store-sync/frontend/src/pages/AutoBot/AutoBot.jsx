import { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertCircle, Bot, Download, FileSpreadsheet, Laptop, Loader2, Play, Square, Trash2, X } from 'lucide-react';
import Button from '../../components/ui/Button';
import ConfirmModal from '../../components/ui/ConfirmModal';
import Select from '../../components/ui/Select';
import PageHeader from '../../components/design/PageHeader';
import Badge from '../../components/design/Badge';
import EmptyState from '../../components/design/EmptyState';
import { formatDateTime } from '../../utils/format';
import {
    cancelAutoBotJob,
    continueAutoBotStore,
    createAutoBotJob,
    deleteAutoBotJob,
    downloadAutoBotFile,
    downloadAutoBotTemplate,
    getAutoBotJobs,
    getAutoBotLaptops,
} from '../../services/autoBotService';
import FileDropzone from '../../components/ui/FileDropzone';
import ListingLaptops from './ListingLaptops';

const STATUS_VARIANT = {
    pending: 'warning',
    claimed: 'accent',
    done: 'success',
    failed: 'error',
    cancelled: 'default',
};

const STATUS_LABEL = {
    pending: 'Pending · waiting for a free laptop',
    claimed: 'Running',
    done: 'Done',
    failed: 'Failed',
    cancelled: 'Cancelled',
};

const COLUMN_HINTS = {
    create: 'The create-listing sheet for this marketplace (store_name, title, price, sku, ...).',
    stock: 'Columns: store_name, sku, price, quantity. A blank price or quantity stays unchanged.',
    sku: 'Columns: store_name, sku, new_sku, upc. sku is the current SKU. A blank upc stays unchanged.',
};

const CARD = 'rounded-xl border border-slate-200 bg-white shadow-xs dark:border-slate-700 dark:bg-slate-900';

const DOT = {
    success: 'bg-emerald-500',
    warning: 'bg-amber-500',
    default: 'bg-slate-400',
};

const POLL_MS = 5000;
const IDLE_POLL_MS = 15000;
const ONLINE_MS = 2 * 60 * 1000;

function hintFor(jobType) {
    return COLUMN_HINTS[(jobType || '').split('-')[1]] || '';
}

function formatTime(value) {
    return value ? formatDateTime(value) : '';
}

// Windows exit codes the bot can end with, in plain words.
const EXIT_CODE_TEXT = {
    3221225786: 'The bot window was closed before it finished.',
    3221225477: 'The bot crashed.',
};

/** Short summary first; the full bot log (tracebacks and all) sits behind a toggle. */
function JobNote({ note }) {
    const [open, setOpen] = useState(false);
    const lines = String(note || '').split('\n');
    const first = lines[0].trim();
    const exit = first.match(/exited with code (\d+)/i);
    const summary = exit && EXIT_CODE_TEXT[Number(exit[1])]
        ? `${EXIT_CODE_TEXT[Number(exit[1])]} (code ${exit[1]})`
        : first;
    const hasMore = lines.length > 1 || summary !== first;
    return (
        <div className="mt-2 rounded-md bg-slate-50 px-3 py-2 text-xs text-slate-600 dark:bg-slate-800/60 dark:text-slate-300">
            <p className="whitespace-pre-line">{summary}</p>
            {hasMore && (
                <>
                    <button
                        type="button"
                        onClick={() => setOpen((o) => !o)}
                        className="mt-1 font-medium text-accent-600 hover:underline dark:text-accent-400"
                    >
                        {open ? 'Hide log' : 'Show log'}
                    </button>
                    {open && <pre className="mt-1 max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px]">{note}</pre>}
                </>
            )}
        </div>
    );
}

function errorText(err, fallback) {
    return err?.response?.data?.error || err?.response?.data?.detail || err?.message || fallback;
}

export default function AutoBot() {
    const [jobTypes, setJobTypes] = useState([]);
    const [jobs, setJobs] = useState([]);
    // Running and waiting jobs first, then the rest in the server's order (newest first).
    const sortedJobs = useMemo(() => {
        const live = (j) => (j.status === 'claimed' ? 0 : j.status === 'pending' ? 1 : 2);
        return jobs.map((j, i) => [j, i]).sort((a, b) => live(a[0]) - live(b[0]) || a[1] - b[1]).map(([j]) => j);
    }, [jobs]);
    const [laptops, setLaptops] = useState([]);
    const [accounts, setAccounts] = useState([]);
    const [canSetUp, setCanSetUp] = useState(false);
    const [now, setNow] = useState(() => Date.now());
    const [jobType, setJobType] = useState('etsy-stock');
    const [storeName, setStoreName] = useState('');
    const [file, setFile] = useState(null);
    const [fileKey, setFileKey] = useState(0);
    const [submitting, setSubmitting] = useState(false);
    const [error, setError] = useState('');
    const [busyId, setBusyId] = useState('');
    const [deleteTarget, setDeleteTarget] = useState(null);
    const [deleting, setDeleting] = useState(false);

    const load = useCallback(async () => {
        try {
            const [jobData, laptopData] = await Promise.all([getAutoBotJobs(), getAutoBotLaptops()]);
            setJobTypes(jobData.job_types || []);
            setJobs(jobData.jobs || []);
            setLaptops(laptopData.laptops || []);
            setAccounts(laptopData.accounts || []);
            setCanSetUp(Boolean(laptopData.can_set_up));
            setNow(laptopData.now ? Date.parse(laptopData.now) : Date.now());
        } catch (err) {
            setError(errorText(err, 'Could not load Auto Bot jobs.'));
        }
    }, []);

    useEffect(() => {
        load();
    }, [load]);

    const active = jobs.some((job) => job.status === 'pending' || job.status === 'claimed');
    useEffect(() => {
        const timer = window.setInterval(load, active ? POLL_MS : IDLE_POLL_MS);
        return () => window.clearInterval(timer);
    }, [active, load]);

    // The stores of the chosen job: AMH for Reverb, AMH-ETSY for Etsy. Both have the value AMH, so the choice stays.
    const stores = jobTypes.find((type) => type.value === jobType)?.stores || [];
    const anyOnline = accounts.some((row) => row.laptop?.online)
        || laptops.some((l) => l.last_used_at && now - Date.parse(l.last_used_at) < ONLINE_MS);
    const anyLaptop = laptops.length > 0 || accounts.some((row) => row.laptop?.started);

    const onSubmit = async (event) => {
        event.preventDefault();
        if (!file) {
            setError('Choose an Excel file.');
            return;
        }
        setSubmitting(true);
        setError('');
        try {
            await createAutoBotJob({ jobType, file, storeName });
            setFile(null);
            setFileKey((key) => key + 1);
            await load();
        } catch (err) {
            setError(errorText(err, 'Could not queue the job.'));
        } finally {
            setSubmitting(false);
        }
    };

    const onCancel = async (job) => {
        setBusyId(job.id);
        setError('');
        try {
            await cancelAutoBotJob(job.id);
            await load();
        } catch (err) {
            setError(errorText(err, 'Could not cancel the job.'));
        } finally {
            setBusyId('');
        }
    };

    const onContinue = async (job) => {
        setBusyId(job.id);
        setError('');
        try {
            await continueAutoBotStore(job.id);
            await load();
        } catch (err) {
            setError(errorText(err, 'Could not continue the store.'));
        } finally {
            setBusyId('');
        }
    };

    const onDelete = async () => {
        if (!deleteTarget) return;
        setDeleting(true);
        setError('');
        try {
            await deleteAutoBotJob(deleteTarget.id);
            setDeleteTarget(null);
            await load();
        } catch (err) {
            setError(errorText(err, 'Could not delete the job.'));
        } finally {
            setDeleting(false);
        }
    };

    const onDownloadTemplate = () => {
        downloadAutoBotTemplate(jobType).catch((err) => setError(errorText(err, 'Could not download the sample.')));
    };

    const onDownload = (job, kind) => {
        downloadAutoBotFile(job.id, kind).catch((err) => setError(errorText(err, 'Download failed.')));
    };

    return (
        <div className="space-y-6">
            <PageHeader
                title="Auto Bot"
                description="Send a Reverb or Etsy Excel to the laptops. A laptop runs the bot, then posts back the rows that finished and the rows that remain."
            />

            {error && (
                <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-900 dark:bg-rose-900/30 dark:text-rose-300">
                    <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                    <span className="flex-1">{error}</span>
                    <button type="button" onClick={() => setError('')} className="shrink-0 opacity-70 hover:opacity-100" aria-label="Dismiss">
                        <X className="h-4 w-4" />
                    </button>
                </div>
            )}

            <div className="grid gap-6 lg:grid-cols-5">
                <form onSubmit={onSubmit} className={`${CARD} flex flex-col lg:col-span-3`}>
                    <div className="border-b border-slate-100 px-5 py-4 dark:border-slate-800">
                        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">New job</h2>
                        <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">Pick the job, the store and the Excel to run.</p>
                    </div>
                    <div className="flex-1 space-y-5 p-5">
                        <div className="grid gap-5 sm:grid-cols-2">
                            <div>
                                <Select
                                    label="Job"
                                    value={jobType}
                                    onChange={(e) => setJobType(e.target.value)}
                                    options={jobTypes.length ? jobTypes : [{ value: jobType, label: jobType }]}
                                />
                                {hintFor(jobType) && (
                                    <p className="mt-1.5 text-xs text-slate-500 dark:text-slate-400">{hintFor(jobType)}</p>
                                )}
                                <button
                                    type="button"
                                    onClick={onDownloadTemplate}
                                    className="mt-2 inline-flex items-center gap-1.5 text-xs font-medium text-accent-600 hover:text-accent-700 hover:underline dark:text-accent-400 dark:hover:text-accent-300"
                                >
                                    <Download className="h-3.5 w-3.5" />
                                    Download sample template
                                </button>
                            </div>
                            <div>
                                <Select
                                    label="Store"
                                    value={storeName}
                                    onChange={(e) => setStoreName(e.target.value)}
                                    options={[{ value: '', label: 'All stores in the file' }, ...stores]}
                                />
                                <p className="mt-1.5 text-xs text-slate-500 dark:text-slate-400">
                                    {storeName
                                        ? 'Only the rows of this store run. A row without a store_name counts as this store.'
                                        : 'One job for each store_name in the file. Each job runs on the laptop of its store.'}
                                </p>
                            </div>
                        </div>

                        <div>
                            <span className="mb-1 block text-sm font-medium text-slate-700 dark:text-slate-300">
                                Excel file <span className="font-normal text-slate-400">(.xlsx)</span>
                            </span>
                            <FileDropzone
                                key={fileKey}
                                id="autobot-file"
                                accept=".xlsx"
                                onChange={(e) => setFile(e.target.files?.[0] || null)}
                                fileName={file?.name ?? null}
                                prompt="Drag an Excel file here, or click to browse"
                            />
                        </div>
                    </div>
                    <div className="flex items-center justify-end border-t border-slate-100 px-5 py-3 dark:border-slate-800">
                        <Button type="submit" disabled={submitting || !file}>
                            {submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Play className="mr-2 h-4 w-4" />}
                            Send to laptops
                        </Button>
                    </div>
                </form>

                <section className={`${CARD} lg:col-span-2`}>
                    <div className="border-b border-slate-100 px-5 py-4 dark:border-slate-800">
                        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Laptops</h2>
                        <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                            One laptop per account runs its Reverb and Etsy jobs, one at a time, oldest first.
                        </p>
                    </div>
                    {anyLaptop && !anyOnline && (
                        <p className="border-b border-amber-200 bg-amber-50 px-5 py-2 text-xs text-amber-800 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200">
                            Every laptop is offline. A job you send will wait until one comes back online.
                        </p>
                    )}
                    <ListingLaptops accounts={accounts} canSetUp={canSetUp} onChanged={load} onError={setError} />
                    {laptops.length > 0 && (
                        <>
                        <h3 className="border-y border-slate-100 bg-slate-50 px-5 py-2 text-xs font-medium text-slate-500 dark:border-slate-800 dark:bg-slate-800/60 dark:text-slate-400">
                            Set up by hand
                        </h3>
                        <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                            {laptops.map((laptop) => {
                                const seen = laptop.last_used_at ? Date.parse(laptop.last_used_at) : 0;
                                const online = seen && now - seen < ONLINE_MS;
                                let state;
                                if (online && laptop.busy) {
                                    state = laptop.job_label
                                        ? `Running ${laptop.job_label}${laptop.job_store ? ` · ${laptop.job_store}` : ''}`
                                        : 'Busy';
                                } else if (online) state = 'Free';
                                else if (seen) state = `Offline · last seen ${formatTime(laptop.last_used_at)}`;
                                else state = 'Never connected';
                                const variant = !online ? 'default' : laptop.busy ? 'warning' : 'success';
                                return (
                                    <li key={laptop.label} className="flex items-center gap-3 px-5 py-3">
                                        <div className="relative rounded-md bg-slate-100 p-2 dark:bg-slate-800">
                                            <Laptop className="h-4 w-4 text-slate-600 dark:text-slate-300" />
                                            <span className={`absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-white dark:ring-slate-900 ${DOT[variant]}`} />
                                        </div>
                                        <div className="min-w-0 flex-1">
                                            <p className="text-sm font-medium text-slate-900 dark:text-slate-100">{laptop.label}</p>
                                            <p className="truncate text-xs text-slate-500 dark:text-slate-400">
                                                {laptop.stores?.length
                                                    ? `Only ${laptop.stores.join(', ')}`
                                                    : laptop.can_run?.length
                                                        ? `Any store · set up: ${laptop.can_run.join(', ')}`
                                                        : laptop.can_run
                                                            ? 'Any store · none set up yet'
                                                            : 'Any store'}
                                            </p>
                                        </div>
                                        <Badge variant={variant} className="max-w-[55%] truncate" title={state}>
                                            {state}
                                        </Badge>
                                    </li>
                                );
                            })}
                        </ul>
                        </>
                    )}
                </section>
            </div>

            <section className={CARD}>
                <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4 dark:border-slate-800">
                    <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                        Jobs {jobs.length > 0 && <span className="ml-1 font-normal text-slate-400">({jobs.length})</span>}
                    </h2>
                    {active && (
                        <span className="inline-flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
                            <Loader2 className="h-3.5 w-3.5 animate-spin" /> Refreshing every {POLL_MS / 1000}s
                        </span>
                    )}
                </div>
                {jobs.length === 0 ? (
                    <EmptyState
                        icon={Bot}
                        title="No jobs yet"
                        description="Choose a job, upload the Excel and send it. A laptop picks it up on its next check."
                    />
                ) : (
                    <>
                    <div className="hidden grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)_auto] gap-6 border-b border-slate-100 bg-slate-50 px-5 py-2 text-xs font-medium text-slate-500 lg:grid dark:border-slate-800 dark:bg-slate-800/60 dark:text-slate-400">
                        <span>Job</span>
                        <span>Progress</span>
                        <span className="w-[22rem] text-right">Files and actions</span>
                    </div>
                    <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                        {sortedJobs.map((job) => {
                            const running = job.status === 'pending' || job.status === 'claimed';
                            const hasCounts = job.done_count !== null && job.done_count !== undefined;
                            const live = !hasCounts && job.live?.total ? job.live : null;
                            const done = live ? live.done : job.done_count;
                            const total = live ? live.total : hasCounts ? job.done_count + (job.remaining_count || 0) : 0;
                            const pct = total ? Math.round((done / total) * 100) : 0;
                            const store = job.store_label || job.store_name;
                            return (
                                <li key={job.id} className="px-5 py-4">
                                    <div className="grid gap-3 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)_auto] lg:items-center lg:gap-6">
                                        <div className="min-w-0">
                                            <div className="flex flex-wrap items-center gap-2">
                                                <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">{job.job_label}</span>
                                                {store && <Badge>{store}</Badge>}
                                                <Badge variant={STATUS_VARIANT[job.status] || 'default'}>
                                                    {STATUS_LABEL[job.status] || job.status}
                                                </Badge>
                                                {job.status === 'pending' && !job.has_laptop && (
                                                    <Badge variant="error">No laptop is set up for {store}</Badge>
                                                )}
                                                {job.status === 'pending' && job.has_laptop && job.queue_position > 1 && (
                                                    <Badge>{job.queue_position - 1} ahead for {job.store_name}</Badge>
                                                )}
                                                {job.live?.waiting && <Badge variant="warning">Needs you at the laptop</Badge>}
                                                {job.held && <Badge variant="error">Etsy restricted this shop</Badge>}
                                            </div>
                                            <p className="mt-1 truncate text-xs text-slate-500 dark:text-slate-400" title={job.file_name}>
                                                <FileSpreadsheet className="mr-1 inline h-3.5 w-3.5 -translate-y-px" aria-hidden />
                                                {job.file_name}
                                            </p>
                                            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                                                Sent {formatTime(job.requested_at)}
                                                {job.completed_at ? ` · ended ${formatTime(job.completed_at)}` : ''}
                                                {job.laptop ? ` · ${job.laptop}` : ''}
                                            </p>
                                        </div>
                                        <div className="min-w-0">
                                            {hasCounts || live ? (
                                                <>
                                                    <div className="flex items-baseline justify-between gap-2 text-xs">
                                                        <span className="font-medium tabular-nums text-slate-900 dark:text-slate-100">
                                                            {done} of {total} {live ? 'processed' : 'finished'}
                                                        </span>
                                                        <span className="tabular-nums text-slate-500 dark:text-slate-400">{pct}%</span>
                                                    </div>
                                                    <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
                                                        <div
                                                            className={`h-full rounded-full ${live ? 'bg-accent-500' : job.remaining_count ? 'bg-amber-500' : 'bg-emerald-500'}`}
                                                            style={{ width: `${pct}%` }}
                                                        />
                                                    </div>
                                                    {job.remaining_count > 0 && (
                                                        <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{job.remaining_count} remaining</p>
                                                    )}
                                                </>
                                            ) : (
                                                <span className="text-xs text-slate-400">
                                                    {job.status === 'claimed' ? 'Starting' : running ? 'Not started yet' : '—'}
                                                </span>
                                            )}
                                        </div>
                                        <div className="flex flex-wrap items-center gap-2 lg:w-[22rem] lg:flex-nowrap lg:justify-end">
                                            <div className="inline-flex overflow-hidden rounded-lg border border-slate-200 bg-white shadow-card dark:border-slate-600 dark:bg-slate-800 dark:shadow-none">
                                                {[
                                                    job.has_remaining_file && ['remaining', 'Remaining'],
                                                    job.has_done_file && ['done', 'Finished'],
                                                    ['input', 'Original'],
                                                ].filter(Boolean).map(([kind, label], i) => (
                                                    <button
                                                        key={kind}
                                                        type="button"
                                                        onClick={() => onDownload(job, kind)}
                                                        title={`Download the ${label.toLowerCase()} file`}
                                                        className={`inline-flex items-center gap-1.5 whitespace-nowrap px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50 dark:text-slate-200 dark:hover:bg-slate-700 ${i ? 'border-l border-slate-200 dark:border-slate-600' : ''}`}
                                                    >
                                                        <Download className="h-3.5 w-3.5" />
                                                        {label}
                                                    </button>
                                                ))}
                                            </div>
                                            {running && (
                                                <Button size="sm" variant="secondary" disabled={busyId === job.id} onClick={() => onCancel(job)}>
                                                    <Square className="mr-1 h-4 w-4" />
                                                    Cancel
                                                </Button>
                                            )}
                                            <button
                                                type="button"
                                                onClick={() => setDeleteTarget(job)}
                                                title="Delete job"
                                                aria-label="Delete job"
                                                className="ml-auto rounded-lg p-2 text-slate-400 transition hover:bg-rose-50 hover:text-rose-600 lg:ml-0 dark:hover:bg-rose-900/30 dark:hover:text-rose-400"
                                            >
                                                <Trash2 className="h-4 w-4" />
                                            </button>
                                        </div>
                                    </div>
                                    {job.live?.waiting && (
                                        <p role="status" className="mt-2 rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-900/20 dark:text-amber-200">
                                            The bot waits for you at the {job.laptop || 'laptop'}: {job.live.waiting}
                                        </p>
                                    )}
                                    {job.held && (
                                        <div className="mt-2 flex flex-wrap items-center justify-between gap-3 rounded-md bg-rose-50 px-3 py-2 text-xs text-rose-800 dark:bg-rose-950/40 dark:text-rose-200">
                                            <p className="min-w-0 flex-1">
                                                Etsy said that access to {store} is restricted, so its Etsy jobs wait. Open the shop
                                                on its laptop. When it opens normally, click Continue.
                                            </p>
                                            <Button size="sm" variant="secondary" disabled={busyId === job.id} onClick={() => onContinue(job)}>
                                                Continue
                                            </Button>
                                        </div>
                                    )}
                                    {job.note && <JobNote note={job.note} />}
                                </li>
                            );
                        })}
                    </ul>
                    </>
                )}
            </section>

            <ConfirmModal
                open={Boolean(deleteTarget)}
                title="Delete job"
                message="Remove this job and its Excel files. If a laptop is running it, the laptop stops that bot on its next check."
                confirmLabel="Delete"
                loading={deleting}
                onClose={() => setDeleteTarget(null)}
                onConfirm={onDelete}
            />
        </div>
    );
}
