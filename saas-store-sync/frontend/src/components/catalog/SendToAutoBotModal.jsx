import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Bot, Download, Loader2, X } from 'lucide-react';
import Button from '../ui/Button';
import ThemedSelect from '../ui/ThemedSelect';
import { vendorName } from '../../utils/format';
import { downloadCatalogBotFile, getAutoBotJobs, prepareCatalogBotFile, sendCatalogBotFile } from '../../services/autoBotService';

const FIELD = 'w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100';
const MUTED = 'text-xs text-slate-500 dark:text-slate-400';
const NOTICE = {
    ok: 'bg-emerald-50 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300',
    wait: 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300',
    error: 'bg-rose-50 text-rose-800 dark:bg-rose-950/40 dark:text-rose-300',
};

const SKIPPED = [
    ['pending', 'Pending, never sent'],
    ['unchanged', 'Not changed since the last bot run'],
    ['not_ready', 'No price or stock yet'],
    ['no_sku', 'No marketplace SKU'],
    ['duplicate', 'Same SKU more than once'],
];

const SCOPES = [
    ['changed', 'Only changed products', 'Price or stock is different from what the bot last updated.'],
    ['all', 'All products', 'Every product matching the filter that has a price and stock ready. A big file can take the bot days.'],
];

// Pending is not a choice: those products are never sent.
const STATUSES = [
    ['', 'Any status'],
    ['synced', 'Synced'],
    ['scraped', 'Scrape'],
    ['needs_attention', 'Needs attention'],
    ['failed', 'Failed'],
];
const STOCKS = [['', 'Any stock'], ['in', 'In stock'], ['out', 'Out of stock (0)']];

function errorText(err, fallback) {
    const data = err?.response?.data;
    return data?.error || data?.detail || err?.message || fallback;
}

function laptopNotice(file) {
    const { state, laptop } = file.laptop || {};
    if (file.active_job) {
        return ['wait', `${file.store_label} already has a price and stock job waiting or running. Let it finish, or cancel it on the Auto Bot page.`];
    }
    if (state === 'free') return ['ok', `${laptop} is online and free. The job starts on its next check.`];
    if (state === 'busy') return ['wait', `${laptop} is online but a job is already running. This one waits its turn.`];
    if (state === 'offline') return ['wait', 'No laptop is online. The job waits until one comes back, and prices may be old by then.'];
    return ['wait', `No laptop is set up for ${file.store_label}. The job waits until a laptop has that store.`];
}

function savedName(storeId) {
    try {
        return localStorage.getItem(`autoBotStoreName:${storeId}`) || '';
    } catch {
        return '';
    }
}

/** 'WMS-ETSY' and 'WMS' are the same account. */
function accountName(name) {
    const text = String(name || '').trim().toUpperCase();
    return text.replace(/[\s_-]*ETSY$/, '').trim() || text;
}

/** Builds the bot's price and stock Excel for a store, lets the user check it, and queues it. */
export default function SendToAutoBotModal({ open, ...props }) {
    // Mounted fresh on every open, so it always starts from the current catalog.
    return open ? <SendToAutoBotDialog key={props.storeId} {...props} /> : null;
}

function SendToAutoBotDialog({ onClose, storeId, storeName, vendors = [], pageStatus = '', pageSearch = '' }) {
    // The bot's name of this store. The last choice for this store stays, else the store's own name.
    const [name, setName] = useState(() => accountName(savedName(storeId) || storeName));
    const [jobTypes, setJobTypes] = useState([]);
    const [jobLabel, setJobLabel] = useState('');
    const [vendorId, setVendorId] = useState('');
    const [scope, setScope] = useState('changed');
    // Starts from the filter already set on the Catalog page.
    const [status, setStatus] = useState(() => (STATUSES.some(([value]) => value === pageStatus) ? pageStatus : ''));
    const [stock, setStock] = useState('');
    const [search, setSearch] = useState(pageSearch);
    const [file, setFile] = useState(null);
    const [loading, setLoading] = useState(true);
    const [busy, setBusy] = useState('');
    const [error, setError] = useState('');
    const [sent, setSent] = useState(null);
    const requestRef = useRef(0);

    const load = useCallback(async () => {
        const request = ++requestRef.current;
        setLoading(true);
        setError('');
        setFile(null);
        if (!name.trim()) {
            setLoading(false);
            setError('Choose the store.');
            return;
        }
        try {
            const data = await prepareCatalogBotFile(storeId, {
                storeName: name.trim(), vendorId, scope, status, stock, search: search.trim(),
            });
            if (request === requestRef.current) setFile(data);
        } catch (err) {
            if (request === requestRef.current) setError(errorText(err, 'Could not build the file. Try again.'));
        } finally {
            if (request === requestRef.current) setLoading(false);
        }
    }, [storeId, name, vendorId, scope, status, stock, search]);

    useEffect(() => {
        // The old file no longer matches the choices, so it cannot be sent while the new one is built.
        requestRef.current += 1;
        setLoading(true);
        const timer = setTimeout(load, 400);
        return () => {
            clearTimeout(timer);
            requestRef.current += 1;
        };
    }, [load]);

    useEffect(() => {
        getAutoBotJobs().then((data) => setJobTypes(data.job_types || [])).catch(() => {});
    }, []);
    // The labels of this store's bot: AMH for Reverb, AMH-ETSY for Etsy. Kept while the next file is built.
    if (file && file.job_label !== jobLabel) setJobLabel(file.job_label);
    const listed = (jobTypes.find((type) => type.label === jobLabel) || jobTypes[0])?.stores || [];
    const storeOptions = [
        // A store whose name is not in the bots' list keeps its own name until another one is chosen.
        ...(name && !listed.some((s) => s.value === name) ? [{ value: name, label: name }] : []),
        ...listed,
    ];

    useEffect(() => {
        const onKey = (e) => { if (e.key === 'Escape' && busy !== 'send') onClose(); };
        document.addEventListener('keydown', onKey);
        return () => document.removeEventListener('keydown', onKey);
    }, [onClose, busy]);

    const run = async (kind, action, fallback) => {
        setBusy(kind);
        setError('');
        try {
            await action();
        } catch (err) {
            setError(errorText(err, fallback));
            // The file is over an hour old, or was rebuilt in another tab.
            if (err?.response?.status === 410) setFile(null);
        } finally {
            setBusy('');
        }
    };

    const download = () => run('file', () => downloadCatalogBotFile(storeId, file.snapshot, file.file_name), 'Download failed.');
    const send = () => run('send', async () => {
        const data = await sendCatalogBotFile(storeId, file.snapshot);
        try {
            localStorage.setItem(`autoBotStoreName:${storeId}`, file.store_name);
        } catch { /* only a convenience */ }
        setSent({ ...data, count: file.count - (data.removed || 0) });
    }, 'Could not send the file. Try again.');

    const filtered = !!(vendorId || status || stock || search.trim());
    const clearFilters = () => {
        setVendorId('');
        setStatus('');
        setStock('');
        setSearch('');
    };

    const ready = !!file && !loading && !busy;
    const [tone, notice] = file ? laptopNotice(file) : [];
    const waits = file && ['offline', 'none'].includes(file.laptop?.state);

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
            role="dialog"
            aria-modal="true"
            aria-labelledby="send-auto-bot-title"
        >
            <div className="flex max-h-[90vh] w-full max-w-xl flex-col rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-700 dark:bg-slate-900">
                <div className="flex shrink-0 items-center justify-between border-b border-slate-200 px-5 py-4 dark:border-slate-700">
                    <div className="flex items-center gap-2">
                        <Bot className="h-5 w-5 text-slate-500 dark:text-slate-400" aria-hidden />
                        <div>
                            <h2 id="send-auto-bot-title" className="text-lg font-semibold text-slate-900 dark:text-slate-100">Send to Auto Bot</h2>
                            <p className={MUTED}>{file?.job_label || 'Price and stock'}</p>
                        </div>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        disabled={busy === 'send'}
                        aria-label="Close"
                        className="rounded-md p-1 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800"
                    >
                        <X className="h-5 w-5" />
                    </button>
                </div>

                {sent ? (
                    <div className="px-5 py-5">
                        <p role="status" className={`rounded-lg px-3 py-2.5 text-sm ${NOTICE.ok}`}>
                            {sent.count.toLocaleString()} product{sent.count === 1 ? '' : 's'} queued for {file?.store_label || sent.store_name}.
                            {sent.removed > 0 && ` ${sent.removed.toLocaleString()} went back to pending since you opened this and were taken out.`}
                            {' '}Follow the progress on the Auto Bot page.
                        </p>
                    </div>
                ) : (
                    <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 py-4">
                        <div>
                            <div className="space-y-1">
                                <span className="block text-sm font-medium text-slate-700 dark:text-slate-300">Store</span>
                                <ThemedSelect className={FIELD} aria-label="Store" value={name} disabled={!!busy} onChange={(e) => setName(e.target.value)}>
                                    {!name && <option value="">Choose the store</option>}
                                    {storeOptions.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
                                </ThemedSelect>
                                <span className={`block ${MUTED}`}>The job runs on the laptop of this store.</span>
                            </div>
                        </div>

                        <div>
                            <div className="mb-1.5 flex items-center justify-between gap-3">
                                <span className="text-sm font-medium text-slate-700 dark:text-slate-300">Filter</span>
                                {filtered && (
                                    <button
                                        type="button"
                                        onClick={clearFilters}
                                        disabled={!!busy}
                                        className="text-xs font-medium text-accent-600 hover:underline dark:text-accent-400"
                                    >
                                        Clear filter
                                    </button>
                                )}
                            </div>
                            <div className="grid gap-2 sm:grid-cols-2">
                                <input
                                    type="search"
                                    className={FIELD}
                                    value={search}
                                    maxLength={200}
                                    disabled={!!busy}
                                    placeholder="Search SKU, title, vendor..."
                                    aria-label="Search SKU, title or vendor"
                                    onChange={(e) => setSearch(e.target.value)}
                                />
                                {vendors.length > 1 && (
                                    <ThemedSelect className={FIELD} aria-label="Vendor" value={vendorId} disabled={!!busy} onChange={(e) => setVendorId(e.target.value)}>
                                        <option value="">All vendors</option>
                                        {vendors.map((v) => (
                                            <option key={String(v.id)} value={String(v.id)}>{vendorName(v.name || v.code) || 'Vendor'}</option>
                                        ))}
                                    </ThemedSelect>
                                )}
                                <ThemedSelect className={FIELD} aria-label="Status" value={status} disabled={!!busy} onChange={(e) => setStatus(e.target.value)}>
                                    {STATUSES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                                </ThemedSelect>
                                <ThemedSelect className={FIELD} aria-label="Stock" value={stock} disabled={!!busy} onChange={(e) => setStock(e.target.value)}>
                                    {STOCKS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                                </ThemedSelect>
                            </div>
                            {pageStatus === 'pending' && !status && (
                                <p className={`mt-1.5 ${MUTED}`}>
                                    The Catalog page is filtered to Pending, but pending products are never sent, so this shows every other status.
                                </p>
                            )}
                        </div>

                        <fieldset disabled={!!busy}>
                            <legend className="text-sm font-medium text-slate-700 dark:text-slate-300">Products</legend>
                            {SCOPES.map(([value, label, hint]) => (
                                <label key={value} className="flex cursor-pointer gap-2.5 py-1.5">
                                    <input type="radio" name="auto-bot-scope" className="mt-1" checked={scope === value} onChange={() => setScope(value)} />
                                    <span>
                                        <span className="block text-sm text-slate-900 dark:text-slate-100">{label}</span>
                                        <span className={`block ${MUTED}`}>{hint}</span>
                                    </span>
                                </label>
                            ))}
                        </fieldset>

                        {loading && (
                            <p role="status" className="flex items-center gap-2 text-sm text-slate-500 dark:text-slate-400">
                                <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Building the file…
                            </p>
                        )}
                        {file && !loading && (
                            <>
                                <div>
                                    <p className="font-semibold text-slate-900 dark:text-slate-100">
                                        {file.count.toLocaleString()} product{file.count === 1 ? '' : 's'} in the file
                                    </p>
                                    <ul className="mt-1.5 space-y-1 text-sm text-slate-500 dark:text-slate-400">
                                        {SKIPPED.filter(([key]) => (key === 'pending' && !status) || file.skipped[key] > 0).map(([key, label]) => (
                                            <li key={key} className="flex justify-between gap-3">
                                                <span>{label}</span>
                                                <span className="tabular-nums text-slate-900 dark:text-slate-100">{file.skipped[key].toLocaleString()}</span>
                                            </li>
                                        ))}
                                    </ul>
                                </div>
                                {file.preview.length > 0 && (
                                    <div>
                                        <div className="overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-700">
                                            <table className="w-full text-left text-xs text-slate-900 dark:text-slate-100">
                                                <thead className="text-slate-500 dark:text-slate-400">
                                                    <tr>
                                                        <th className="px-3 py-2 font-medium">store_name</th>
                                                        <th className="px-3 py-2 font-medium">sku</th>
                                                        <th className="px-3 py-2 text-right font-medium">price</th>
                                                        <th className="px-3 py-2 text-right font-medium">quantity</th>
                                                    </tr>
                                                </thead>
                                                <tbody>
                                                    {file.preview.map((row) => (
                                                        <tr key={row.sku} className="border-t border-slate-200 dark:border-slate-700">
                                                            <td className="px-3 py-2">{row.store_name}</td>
                                                            <td className="whitespace-nowrap px-3 py-2">{row.sku}</td>
                                                            <td className="px-3 py-2 text-right tabular-nums">
                                                                {row.price || <span className="text-slate-500 dark:text-slate-400">blank</span>}
                                                            </td>
                                                            <td className="px-3 py-2 text-right tabular-nums">{row.quantity}</td>
                                                        </tr>
                                                    ))}
                                                </tbody>
                                            </table>
                                        </div>
                                        <p className={`mt-1.5 ${MUTED}`}>
                                            First rows of the file. A failed product goes with stock 0 and a blank price, so its price stays as it is.
                                        </p>
                                    </div>
                                )}
                                <p role="status" className={`rounded-lg px-3 py-2.5 text-sm ${NOTICE[tone]}`}>{notice}</p>
                            </>
                        )}
                        {error && <p role="alert" className={`rounded-lg px-3 py-2.5 text-sm ${NOTICE.error}`}>{error}</p>}
                    </div>
                )}

                <div className="flex shrink-0 flex-wrap justify-end gap-2 border-t border-slate-200 px-5 py-4 dark:border-slate-700">
                    {sent ? (
                        <>
                            <Button variant="secondary" onClick={onClose}>Close</Button>
                            <Link
                                to="/auto-bot"
                                className="inline-flex items-center rounded-lg bg-accent-600 px-4 py-2 text-sm font-medium text-white hover:bg-accent-700 dark:bg-accent-500 dark:hover:bg-accent-400"
                            >
                                Open Auto Bot page
                            </Link>
                        </>
                    ) : (
                        <>
                            {!file && !loading && <Button variant="secondary" onClick={load}>Refresh</Button>}
                            <Button variant="secondary" onClick={download} disabled={!ready || !file.count}>
                                <Download className="h-4 w-4" aria-hidden />
                                {busy === 'file' ? 'Downloading…' : 'Download Excel to check'}
                            </Button>
                            <Button onClick={send} disabled={!ready || !file.count || file.active_job}>
                                {busy === 'send' ? 'Sending…' : waits ? 'Queue for later' : 'Send to bot'}
                            </Button>
                        </>
                    )}
                </div>
            </div>
        </div>
    );
}
