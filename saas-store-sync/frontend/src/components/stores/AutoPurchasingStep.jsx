import { useEffect, useMemo, useRef, useState } from 'react';
import { CalendarClock, History, Plus, ShoppingCart, Trash2, Upload } from 'lucide-react';
import Button from '../ui/Button';
import { FileDropTarget } from '../ui/FileDropzone';
import Input from '../ui/Input';
import Select from '../ui/Select';
import { RunTimesEditor } from './ScheduleCard';
import { getMyPurchaseAccounts } from '../../services/storeService';
import { getDetachedOrders, importOrdersFile, linkDetachedOrders } from '../../services/listingService';

/** Auto buying vendors per store Region. Codes match the backend (Store.AUTO_BUY_VENDORS_BY_REGION). */
export const AUTO_BUY_VENDORS_BY_REGION = {
    USA: [
        { value: 'amazon', label: 'Amazon US' },
        { value: 'ebay', label: 'eBay US' },
    ],
    AU: [
        { value: 'amazon_au', label: 'Amazon AU' },
        { value: 'ebay_au', label: 'eBay AU' },
        { value: 'costco_au', label: 'Costco AU' },
        { value: 'costway_au', label: 'Costway AU' },
    ],
};

export const autoBuyVendorsForRegion = (region) => AUTO_BUY_VENDORS_BY_REGION[region] || [];

export const autoBuyVendorLabel = (code) => {
    const all = Object.values(AUTO_BUY_VENDORS_BY_REGION).flat();
    return all.find((v) => v.value === code)?.label || code || '';
};

/** Labels for a store's vendor list, e.g. "Amazon AU, Costco AU". */
export const autoBuyVendorsLabel = (codes) => (codes || []).map(autoBuyVendorLabel).filter(Boolean).join(', ');

export const NEW_ACCOUNT = 'new';
const emptyNewAccount = () => ({ name: '', chrome_profile: '', email: '' });

/** Timezones for the order schedule, per store Region (same lists as Auto Scheduling). */
const ORDER_TIMEZONES = {
    USA: [
        { value: 'America/New_York', label: 'Eastern (New York)' },
        { value: 'America/Chicago', label: 'Central (Chicago)' },
        { value: 'America/Denver', label: 'Mountain (Denver)' },
        { value: 'America/Los_Angeles', label: 'Pacific (Los Angeles)' },
    ],
    AU: [
        { value: 'Australia/Sydney', label: 'Sydney (AEST)' },
        { value: 'Australia/Melbourne', label: 'Melbourne (AEST)' },
        { value: 'Australia/Perth', label: 'Perth (AWST)' },
        { value: 'Australia/Brisbane', label: 'Brisbane (AEST)' },
    ],
};
const orderTimezones = (region) => ORDER_TIMEZONES[region] || ORDER_TIMEZONES.USA;
const defaultOrderTimezone = (region) => orderTimezones(region)[0].value;
const ORDER_MAX_TIMES = 12;
const ORDER_DEFAULT_TIME = '09:00';

const emptySchedule = (region) => ({
    auto_process: false,
    process_times: [ORDER_DEFAULT_TIME],
    process_timezone: defaultOrderTimezone(region),
});

/** Form rows from a saved store (``store.auto_buy_vendors`` from the API). */
export function autoBuyRowsFromStore(store) {
    return (store?.auto_buy_vendors || []).map((r) => ({
        vendor: r.vendor,
        account: r.account ? String(r.account.id) : '',
        account_new: emptyNewAccount(),
        auto_process: !!r.auto_process,
        process_times: r.process_times?.length ? r.process_times : [ORDER_DEFAULT_TIME],
        process_timezone: r.process_timezone || defaultOrderTimezone(store?.region),
        process_pending: !!r.process_pending,
        process_last_run_at: r.process_last_run_at || null,
        process_last_message: r.process_last_message || '',
    }));
}

/** Order schedule fields of one row for the request. */
function schedulePayload(r, region) {
    return {
        auto_process: !!r.auto_process,
        process_times: r.auto_process ? (r.process_times || []) : [],
        process_timezone: r.process_timezone || defaultOrderTimezone(region),
    };
}

/** ``auto_buy_vendors`` for the store create / update request. Rows not valid for the Region are dropped. */
export function buildAutoBuyPayload(form) {
    const allowed = autoBuyVendorsForRegion(form.region).map((v) => v.value);
    const rows = (form.auto_buy_vendors || []).filter((r) => r.vendor && allowed.includes(r.vendor));
    return {
        auto_buy_vendors: rows.map((r) => {
            const schedule = schedulePayload(r, form.region);
            if (r.account === NEW_ACCOUNT) {
                // US: a name. The buying laptop makes the Chrome profile itself.
                const field = form.region === 'USA' ? 'name' : 'chrome_profile';
                const value = (r.account_new?.[field] || '').trim();
                return value
                    ? { vendor: r.vendor, account_new: { [field]: value, email: (r.account_new?.email || '').trim() }, ...schedule }
                    : { vendor: r.vendor, account: null, ...schedule };
            }
            return { vendor: r.vendor, account: r.account || null, ...schedule };
        }),
    };
}

const REGION_LABELS = { USA: 'USA', AU: 'Australia' };

/**
 * Old orders for the record: a Kogan (.xlsx) or BigW (.csv) orders export. They show on the Orders
 * page but are never checked or bought. Settings: uploads now (and offers orders kept from a deleted
 * store). Create: the file is held and uploaded right after the store is created.
 */
function OldOrdersSection({ storeId, historyFile, onHistoryFileChange }) {
    const inputRef = useRef(null);
    const [busy, setBusy] = useState(false);
    const [note, setNote] = useState(null);
    const [groups, setGroups] = useState([]);
    const [linking, setLinking] = useState('');

    const loadGroups = () => {
        if (!storeId) return;
        getDetachedOrders(storeId)
            .then((res) => setGroups(res.data?.groups || []))
            .catch(() => setGroups([]));
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
    useEffect(loadGroups, [storeId]);

    const chosen = (e) => {
        const file = e.target.files?.[0];
        e.target.value = '';
        if (!file) return;
        if (!storeId) {
            onHistoryFileChange?.(file);
            return;
        }
        setBusy(true);
        setNote(null);
        importOrdersFile(storeId, file, { history: true })
            .then((res) => setNote({ ok: true, text: res.data?.message || 'Old orders uploaded.' }))
            .catch((err) => setNote({ ok: false, text: err.response?.data?.detail || 'Could not upload the orders file.' }))
            .finally(() => setBusy(false));
    };

    const link = (g) => {
        setLinking(g.store_name);
        setNote(null);
        linkDetachedOrders(storeId, g.store_name, g.marketplace)
            .then((res) => { setNote({ ok: true, text: res.data?.message || 'Orders linked.' }); loadGroups(); })
            .catch((err) => setNote({ ok: false, text: err.response?.data?.detail || 'Could not link the orders.' }))
            .finally(() => setLinking(''));
    };

    return (
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900/60">
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                    <p className="flex items-center gap-2 text-sm font-semibold text-slate-900 dark:text-slate-100">
                        <History className="h-4 w-4 text-accent-600 dark:text-accent-400" aria-hidden /> Old orders
                    </p>
                    <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">
                        Upload your previous orders (Kogan .xlsx or BigW .csv export, same format as the portal file) to see them
                        on the Orders page. They are kept for the record only and never bought.
                    </p>
                </div>
                <input ref={inputRef} type="file" accept=".xlsx,.csv" className="hidden" onChange={chosen} />
                <FileDropTarget inputRef={inputRef} accept=".xlsx,.csv" disabled={busy}>
                    <Button type="button" variant="secondary" size="sm" onClick={() => inputRef.current?.click()} disabled={busy}>
                    <Upload className={`mr-1.5 inline h-4 w-4 ${busy ? 'animate-pulse' : ''}`} aria-hidden />
                    {busy ? 'Uploading…' : 'Upload old orders'}
                </Button>
                </FileDropTarget>
            </div>
            {!storeId && historyFile && (
                <p className="mt-3 flex items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700 dark:bg-slate-800/50 dark:text-slate-300">
                    <span className="truncate">{historyFile.name} · uploaded when the store is created</span>
                    <button type="button" className="text-rose-600 hover:underline" onClick={() => onHistoryFileChange?.(null)}>Remove</button>
                </p>
            )}
            {note && (
                <p className={`mt-3 rounded-lg px-3 py-2 text-xs ${note.ok
                    ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-900/20 dark:text-emerald-300'
                    : 'bg-rose-50 text-rose-700 dark:bg-rose-900/20 dark:text-rose-300'}`}
                >
                    {note.text}
                </p>
            )}
            {storeId && groups.length > 0 && (
                <div className="mt-3 space-y-2 border-t border-slate-100 pt-3 dark:border-slate-800">
                    <p className="text-xs font-medium text-slate-700 dark:text-slate-300">Orders kept from deleted stores</p>
                    {groups.map((g) => (
                        <div key={`${g.store_name}-${g.marketplace}`} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2 text-xs dark:bg-slate-800/50">
                            <span className="text-slate-700 dark:text-slate-300">
                                <span className="font-medium">{g.store_name || 'Deleted store'}</span>
                                {g.marketplace ? ` (${g.marketplace})` : ''} · {g.count} order{g.count === 1 ? '' : 's'}
                                {g.removed_at && <span className="text-slate-500"> · removed {new Date(g.removed_at).toLocaleDateString()}</span>}
                            </span>
                            <Button type="button" variant="secondary" size="sm" onClick={() => link(g)} disabled={!!linking}>
                                {linking === g.store_name ? 'Linking…' : 'Link to this store'}
                            </Button>
                        </div>
                    ))}
                </div>
            )}
        </div>
    );
}


/**
 * One vendor's order schedule: at each time the laptop fetches the orders, they are checked for stock
 * and profit, and this vendor's orders that are ready to buy are sent to the laptop to buy.
 */
function OrderScheduleSection({ row, region, onChange }) {
    const label = autoBuyVendorLabel(row.vendor);
    const times = row.process_times?.length ? row.process_times : [ORDER_DEFAULT_TIME];
    const toggleId = `order-schedule-${row.vendor}`;
    return (
        <div className="mt-3 rounded-lg border border-slate-200 p-3 dark:border-slate-700">
            <div className="flex items-start gap-3">
                <CalendarClock className="mt-0.5 h-4 w-4 shrink-0 text-slate-500 dark:text-slate-400" aria-hidden />
                <div className="min-w-0 flex-1">
                    <label htmlFor={toggleId} className="text-sm font-medium text-slate-800 dark:text-slate-200">
                        Buy {label} orders on a schedule
                    </label>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                        At each time the laptop fetches the new orders, they are checked for stock and profit, then only
                        the {label} orders placed that day that are ready to buy are sent to the laptop. Orders from
                        earlier days, loss orders, orders with problems and other vendors&apos; orders wait for you.
                    </p>
                </div>
                <label className="relative inline-flex shrink-0 cursor-pointer items-center">
                    <input
                        id={toggleId}
                        type="checkbox"
                        checked={!!row.auto_process}
                        onChange={(e) => onChange({
                            auto_process: e.target.checked,
                            process_times: times,
                            process_timezone: row.process_timezone || defaultOrderTimezone(region),
                        })}
                        className="peer sr-only"
                    />
                    <div className="peer h-5 w-9 rounded-full bg-slate-300 after:absolute after:inset-s-[2px] after:top-[2px] after:h-4 after:w-4 after:rounded-full after:bg-white after:transition-all after:content-[''] peer-checked:bg-accent-500 peer-checked:after:translate-x-full peer-checked:after:border-white peer-focus:ring-2 peer-focus:ring-accent-400 dark:bg-slate-600"></div>
                </label>
            </div>
            {row.auto_process && (
                <div className="mt-3 grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,14rem)] sm:items-start">
                    <RunTimesEditor
                        times={times}
                        onChange={(next) => onChange({ process_times: next })}
                        maxTimes={ORDER_MAX_TIMES}
                        defaultTime={ORDER_DEFAULT_TIME}
                        label="Order times"
                        idPrefix={`${label} order`}
                    />
                    <Select
                        label="Timezone"
                        value={row.process_timezone || defaultOrderTimezone(region)}
                        onChange={(e) => onChange({ process_timezone: e.target.value })}
                        options={orderTimezones(region)}
                    />
                </div>
            )}
            {(row.process_pending || row.process_last_message) && (
                <p className="mt-3 rounded-md bg-slate-50 px-3 py-2 text-xs text-slate-600 dark:bg-slate-800/50 dark:text-slate-300">
                    {row.process_pending
                        ? `Running now: ${row.process_last_message}`
                        : `Last run${row.process_last_run_at ? ` (${new Date(row.process_last_run_at).toLocaleString()})` : ''}: ${row.process_last_message}`}
                </p>
            )}
        </div>
    );
}

function accountLabel(a, region) {
    if (region === 'USA') return `${a.name}${a.email ? ` · ${a.email}` : ''}`;
    const where = a.chrome_profile || a.user_data_dir;
    return `${a.name} · profile "${where}"${a.email ? ` · ${a.email}` : ''}`;
}

/**
 * Step 4 of the store wizard: the vendors this store buys its orders from, each with the purchase
 * account (Chrome profile on the worker laptop, signed in to that vendor) it buys with.
 */
export default function AutoPurchasingStep({ region, rows, onRowsChange, storeId = null, historyFile = null, onHistoryFileChange = null }) {
    const vendorOptions = autoBuyVendorsForRegion(region);
    const allowed = vendorOptions.map((v) => v.value);
    const visibleRows = (rows || []).filter((r) => !r.vendor || allowed.includes(r.vendor));
    const [accounts, setAccounts] = useState([]);

    useEffect(() => {
        let alive = true;
        getMyPurchaseAccounts(region)
            .then((list) => { if (alive) setAccounts(list); })
            .catch(() => { if (alive) setAccounts([]); });
        return () => { alive = false; };
    }, [region]);

    const accountsFor = useMemo(() => (vendor) => accounts.filter((a) => a.vendor === vendor), [accounts]);
    // US: never filled in. The first account can belong to another brand, with its own laptop, card and IP.
    const isUs = region === 'USA';
    const defaultAccount = (vendor) => {
        const list = accountsFor(vendor);
        if (!list.length) return NEW_ACCOUNT;
        return isUs ? '' : String(list[0].id);
    };

    // Fill in a sensible account once the account list has loaded.
    useEffect(() => {
        if (!accounts.length || !visibleRows.some((r) => r.vendor && !r.account)) return;
        onRowsChange(visibleRows.map((r) => (r.vendor && !r.account ? { ...r, account: defaultAccount(r.vendor) } : r)));
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [accounts]);

    const update = (i, patch) => onRowsChange(visibleRows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
    const remove = (i) => onRowsChange(visibleRows.filter((_, j) => j !== i));
    const used = visibleRows.map((r) => r.vendor);
    const free = vendorOptions.filter((v) => !used.includes(v.value));
    const add = () => {
        const vendor = free[0]?.value;
        if (!vendor) return;
        onRowsChange([...visibleRows, { vendor, account: defaultAccount(vendor), account_new: emptyNewAccount(), ...emptySchedule(region) }]);
    };

    return (
        <div className="w-full max-w-3xl space-y-4">
            <div>
                <h3 className="flex items-center gap-2 text-base font-semibold text-slate-900 dark:text-slate-100">
                    <ShoppingCart className="h-4 w-4 text-accent-600 dark:text-accent-400" aria-hidden />
                    Auto Purchasing
                </h3>
                <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">
                    Vendors this store buys its orders from ({REGION_LABELS[region] || region || 'Region not set'}).
                    With at least one vendor the store appears on the Orders page, where orders are fetched, checked
                    for stock and profit, and bought when you click Process, or at the times you set for a vendor.
                </p>
            </div>

            {visibleRows.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-300 px-6 py-8 text-center dark:border-slate-600">
                    <p className="text-sm font-medium text-slate-700 dark:text-slate-200">Not an auto-purchase store</p>
                    <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">Add a vendor to buy this store&apos;s orders automatically.</p>
                    <Button type="button" variant="secondary" size="sm" className="mt-4" onClick={add} disabled={!free.length}>
                        <Plus className="mr-1.5 inline h-4 w-4" aria-hidden /> Add vendor
                    </Button>
                </div>
            ) : (
                <div className="space-y-3">
                    {visibleRows.map((row, i) => {
                        const list = accountsFor(row.vendor);
                        const isNew = row.account === NEW_ACCOUNT;
                        const missingProfile = isNew && !(row.account_new?.[isUs ? 'name' : 'chrome_profile'] || '').trim();
                        const label = autoBuyVendorLabel(row.vendor);
                        return (
                            <div key={`${row.vendor}-${i}`} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900/60">
                                <div className="grid gap-3 sm:grid-cols-[minmax(0,12rem)_minmax(0,1fr)_auto] sm:items-end">
                                    <Select
                                        label="Vendor"
                                        value={row.vendor}
                                        onChange={(e) => update(i, { vendor: e.target.value, account: defaultAccount(e.target.value), account_new: emptyNewAccount(), ...emptySchedule(region) })}
                                        options={vendorOptions.filter((v) => v.value === row.vendor || !used.includes(v.value))}
                                    />
                                    <Select
                                        label="Purchase account"
                                        value={row.account || ''}
                                        onChange={(e) => update(i, { account: e.target.value })}
                                        options={[
                                            ...(row.account ? [] : [{ value: '', label: 'Choose the purchase account…' }]),
                                            ...list.map((a) => ({ value: String(a.id), label: accountLabel(a, region) })),
                                            { value: NEW_ACCOUNT, label: '+ New purchase account…' },
                                        ]}
                                    />
                                    <Button
                                        type="button"
                                        variant="ghost"
                                        size="sm"
                                        className="justify-center text-rose-600 hover:text-rose-700 sm:mb-0.5"
                                        onClick={() => remove(i)}
                                        title={`Remove ${autoBuyVendorLabel(row.vendor)}`}
                                    >
                                        <Trash2 className="h-4 w-4" aria-hidden />
                                        <span className="sr-only">Remove</span>
                                    </Button>
                                </div>
                                {isUs && !row.account && list.length > 0 && (
                                    <p className="mt-3 text-xs text-amber-700 dark:text-amber-400">
                                        {list.length > 1
                                            ? `Choose the account this store buys with. Until then its ${label} orders cannot be bought.`
                                            : `Until you choose, this store buys with ${list[0].name}, your only ${label} account.`}
                                    </p>
                                )}
                                {isNew && (
                                    <div className="mt-3 grid gap-3 rounded-lg bg-slate-50 p-3 sm:grid-cols-2 dark:bg-slate-800/50">
                                        {isUs ? (
                                            <Input
                                                label="Name of the account"
                                                placeholder={`e.g. AMH ${label.replace(' US', '')}`}
                                                maxLength={100}
                                                value={row.account_new?.name || ''}
                                                onChange={(e) => update(i, { account_new: { ...row.account_new, name: e.target.value } })}
                                            />
                                        ) : (
                                            <Input
                                                label="Chrome profile on the laptop"
                                                placeholder="e.g. Default or Profile 3"
                                                value={row.account_new?.chrome_profile || ''}
                                                onChange={(e) => update(i, { account_new: { ...row.account_new, chrome_profile: e.target.value } })}
                                            />
                                        )}
                                        <Input
                                            label="Account email (optional)"
                                            placeholder={`${autoBuyVendorLabel(row.vendor)} login email`}
                                            value={row.account_new?.email || ''}
                                            onChange={(e) => update(i, { account_new: { ...row.account_new, email: e.target.value } })}
                                        />
                                        {missingProfile && (
                                            <p className="text-xs text-amber-700 sm:col-span-2 dark:text-amber-400">
                                                Enter the {isUs ? 'name' : 'Chrome profile'}, or {label} orders cannot be bought with Process.
                                            </p>
                                        )}
                                    </div>
                                )}
                                <OrderScheduleSection row={row} region={region} onChange={(patch) => update(i, patch)} />
                            </div>
                        );
                    })}
                    {free.length > 0 && (
                        <Button type="button" variant="secondary" size="sm" onClick={add}>
                            <Plus className="mr-1.5 inline h-4 w-4" aria-hidden /> Add vendor
                        </Button>
                    )}
                </div>
            )}

            {visibleRows.length > 0 && (
                <OldOrdersSection storeId={storeId} historyFile={historyFile} onHistoryFileChange={onHistoryFileChange} />
            )}

            <p className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-xs leading-relaxed text-slate-600 dark:border-slate-700 dark:bg-slate-800/40 dark:text-slate-400">
                {isUs
                    ? 'A purchase account is one Amazon or eBay login with a card saved there. You sign in to it once, on the '
                        + 'buying laptop of this store (Orders, Buying laptops). '
                    : 'A purchase account is a Chrome profile on the worker laptop (a folder in C:\\OrderBot\\chrome-profiles) '
                        + 'signed in to that vendor with a card saved on the vendor site. '}
                No passwords or card numbers are stored here.
                One account can serve several stores. An order whose items come from different vendors is bought by hand.
            </p>
        </div>
    );
}
