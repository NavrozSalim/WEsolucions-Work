import { useEffect, useState } from 'react';
import { AlertTriangle, Check, CheckCircle2, Clock, Copy, History, Loader2, Pencil, RefreshCw, UploadCloud, X } from 'lucide-react';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';
import Select from '../../components/ui/Select';
import { getTrackingCouriers, getUploadTrackingPlan, saveTrackingCouriers, startUploadTracking } from '../../services/listingService';

// Tracking Bot: tracking numbers read from the vendor ("Track package"), with Replace for each. AU: its own laptop.
// US: the buying laptop of the store reads them. And the status line of the store's laptop bots (order bot, fetch
// laptop, Tracking Bot, inventory bot).

function shortTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const sameDay = d.toDateString() === new Date().toDateString();
    const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    return sameDay ? time : `${d.toLocaleDateString([], { day: 'numeric', month: 'short' })} ${time}`;
}

/** The day an order arrives, as the vendor's page said: of its first tracking number that has one, or of what has not shipped. */
export function trackingArrival(order) {
    const t = order?.tracking;
    return (t?.current || []).find((r) => r.arrival?.first)?.arrival || (t?.arrival?.first ? t.arrival : null);
}

/** "Arriving Mon, Jan 4", "Arriving Jan 5 – Jan 8", "Delivered Wed, Dec 30", or "Was due Mon, Dec 28" once that day is over. */
function arrivalText(a) {
    const show = (iso, opts) => new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric', ...opts });
    const range = a.last && a.last !== a.first;
    const day = range ? `${show(a.first)} – ${show(a.last)}` : show(a.first, { weekday: 'short' });
    return `${a.delivered ? 'Delivered' : a.passed ? 'Was due' : 'Arriving'} ${day}`;
}

function Arrival({ arrival, className = '' }) {
    if (!arrival?.first) return null;
    const tone = arrival.delivered ? 'text-emerald-600 dark:text-emerald-400'
        : arrival.passed ? 'text-amber-600 dark:text-amber-400' : 'text-slate-600 dark:text-slate-300';
    const read = shortTime(arrival.read_at);
    return (
        <span
            title={`The vendor's page says: "${arrival.text}"${read ? ` · read ${read}` : ''}${arrival.passed ? ' · Get tracking reads it again' : ''}`}
            className={`text-xs font-medium ${tone} ${className}`}
        >
            {arrivalText(arrival)}
        </span>
    );
}

function nameWarning(note) {
    const m = /name on the vendor's tracking page \(([^)]*)\) is not the customer \(([^)]*)\)/i.exec(note || '');
    return m ? `Name on Amazon's tracking page (${m[1]}) is not the customer (${m[2]})` : '';
}

function CopyChip({ value }) {
    const [copied, setCopied] = useState(false);
    const copy = () => {
        try {
            navigator.clipboard?.writeText(value);
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
        } catch {
            /* clipboard not allowed: nothing to do */
        }
    };
    return (
        <button
            type="button"
            onClick={copy}
            title={copied ? 'Copied' : `Copy tracking number: ${value}`}
            className="inline-flex min-w-0 max-w-full items-center gap-1 rounded-md bg-slate-100 px-1.5 py-0.5 font-mono text-xs font-medium text-slate-800 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-100 dark:hover:bg-slate-700"
        >
            <span className="truncate">{value}</span>
            {copied ? <Check className="h-3 w-3 shrink-0 text-emerald-500" /> : <Copy className="h-3 w-3 shrink-0 opacity-50" />}
        </button>
    );
}

function IconButton({ title, onClick, children, disabled = false }) {
    return (
        <button
            type="button"
            title={title}
            aria-label={title}
            onClick={onClick}
            disabled={disabled}
            className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 disabled:opacity-40 dark:hover:bg-slate-800 dark:hover:text-slate-200"
        >
            {children}
        </button>
    );
}

function SmallButton({ title, onClick, children, disabled = false }) {
    return (
        <button
            type="button"
            title={title}
            onClick={onClick}
            disabled={disabled}
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-1.5 py-0.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
        >
            {children}
        </button>
    );
}

/** US stores: "Mark uploaded", for a number the user put on the marketplace order themselves. Undo takes it back. */
function MarkUploadedButton({ row, uploadTo, onMarkUploaded, marking, compact }) {
    const where = uploadTo || 'the marketplace';
    if (row.upload_status === 'manual') {
        return (
            <span className="inline-flex min-w-0 items-center gap-1 text-xs">
                <span className="inline-flex min-w-0 items-center gap-1 font-medium text-emerald-600 dark:text-emerald-400" title={row.upload_note || `On ${where}`}>
                    <CheckCircle2 className="h-3 w-3 shrink-0" />
                    <span className="truncate">{compact ? 'Uploaded' : `On ${where} · by you`}</span>
                </span>
                <button
                    type="button"
                    disabled={marking}
                    onClick={() => onMarkUploaded(false)}
                    title="Not uploaded after all: take the mark away"
                    className="shrink-0 rounded px-1 text-slate-500 underline-offset-2 hover:underline disabled:opacity-50 dark:text-slate-400"
                >
                    {marking ? 'Saving…' : 'Undo'}
                </button>
            </span>
        );
    }
    if (!row.can_mark_uploaded) return null;
    return (
        <SmallButton
            title={`You put this number on the ${uploadTo || 'marketplace'} order yourself: the order becomes Completed`}
            onClick={() => onMarkUploaded(true)}
            disabled={marking}
        >
            {marking ? <Loader2 className="h-3 w-3 animate-spin" /> : <CheckCircle2 className="h-3 w-3" />} Mark uploaded
        </SmallButton>
    );
}

const UPLOAD_DONE = ['verified', 'already'];
const UPLOAD_PROBLEM = ['failed', 'not_verified'];

/** "Uploaded on marketplace" tickbox: the user pasted the number on the marketplace order themselves. */
function UploadedTick({ row, onMarkUploaded, marking, compact }) {
    const manual = row.upload_status === 'manual';
    if (!onMarkUploaded || !(row.can_mark_uploaded || manual)) return null;
    return (
        <label
            className="inline-flex shrink-0 cursor-pointer items-center gap-1 text-xs text-slate-600 dark:text-slate-300"
            title={manual ? (row.upload_note || 'Uploaded on the marketplace') : 'Tick after you paste this number on the marketplace order yourself'}
        >
            <input
                type="checkbox"
                role="switch"
                className="peer sr-only"
                checked={manual}
                disabled={marking}
                onChange={(e) => onMarkUploaded(e.target.checked)}
            />
            <span
                aria-hidden="true"
                className={`relative inline-block h-3.5 w-6 shrink-0 rounded-full transition-colors peer-focus-visible:ring-2 peer-focus-visible:ring-accent-500 ${manual ? 'bg-emerald-500' : 'bg-slate-300 dark:bg-slate-600'} ${marking ? 'opacity-50' : ''}`}
            >
                <span className={`absolute top-0.5 h-2.5 w-2.5 rounded-full bg-white shadow transition-all ${manual ? 'left-3' : 'left-0.5'}`} />
            </span>
            <span className={compact ? '@max-[12rem]/tracking:sr-only' : ''}>{marking ? 'Saving…' : 'Uploaded'}</span>
        </label>
    );
}

/** Upload to the marketplace: what the laptop did with this number, the Upload button (Kogan / Big W / Reverb / Etsy),
 *  and the "Uploaded on marketplace" tickbox (every marketplace). ``markButton`` (US stores): a button instead of it. */
export function UploadStatus({ row, uploadTo, onUpload, uploading, onMarkUploaded, marking, compact = false, markButton = false }) {
    const note = row.upload_note || '';
    const button = markButton && onMarkUploaded;
    const tick = button
        ? <MarkUploadedButton compact={compact} row={row} uploadTo={uploadTo} onMarkUploaded={onMarkUploaded} marking={marking} />
        : <UploadedTick compact={compact} row={row} onMarkUploaded={onMarkUploaded} marking={marking} />;
    if (button && row.upload_status === 'manual') return tick;
    if (compact && row.upload_status === 'manual' && onMarkUploaded) return tick;
    if (row.upload_status === 'manual') {
        return (
            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 pl-0.5">
                <span className="inline-flex items-center gap-1 text-xs font-medium text-emerald-600 dark:text-emerald-400" title={note}>
                    <CheckCircle2 className="h-3 w-3" />
                    On {uploadTo || 'marketplace'}{/by you|marked uploaded/i.test(note) ? ' · by you' : ''}
                </span>
                {tick}
            </div>
        );
    }
    const botCan = uploadTo && !row.vendor_own_number;
    if (uploadTo && row.vendor_own_number) {
        return (
            <div className={compact ? 'flex shrink-0 items-center gap-1 text-xs' : 'flex flex-wrap items-center gap-x-2 gap-y-0.5 pl-0.5 text-xs'}>
                <span className="text-slate-500 dark:text-slate-400" title="Amazon's own TBA numbers can only be tracked on Amazon, so they are not uploaded to the marketplace">
                    {compact ? 'TBA' : 'TBA – not uploaded'}
                </span>
                {tick}
            </div>
        );
    }
    if (botCan && row.upload_pending && row.upload_attention) {
        return (
            <p className="flex items-center gap-1 pl-0.5 text-xs font-medium text-amber-600 dark:text-amber-400" title={row.upload_attention}>
                <AlertTriangle className="h-3 w-3 shrink-0" />
                {compact ? 'Needs you' : `Needs you on the laptop: ${row.upload_attention}`}
            </p>
        );
    }
    if (botCan && (uploading || row.upload_pending)) {
        return (
            <p className="flex items-center gap-1 pl-0.5 text-xs text-sky-600 dark:text-sky-400" title={note}>
                <Loader2 className="h-3 w-3 animate-spin" />
                {compact ? 'Uploading…' : `Uploading to ${uploadTo}…`}
            </p>
        );
    }
    if (botCan && UPLOAD_DONE.includes(row.upload_status)) {
        return (
            <p className="flex items-center gap-1 pl-0.5 text-xs font-medium text-emerald-600 dark:text-emerald-400" title={note}>
                <CheckCircle2 className="h-3 w-3" />
                <span className="truncate">On {uploadTo}</span>
            </p>
        );
    }
    const problem = botCan && UPLOAD_PROBLEM.includes(row.upload_status);
    const label = !botCan ? '' : problem ? 'Upload failed' : row.upload_status === 'skipped' ? 'Not uploaded'
        : row.upload_status === 'dry_run' ? 'Dry run only' : '';
    return (
        <div className={compact ? 'flex shrink-0 items-center gap-1 text-xs' : 'flex flex-wrap items-center gap-x-2 gap-y-0.5 pl-0.5 text-xs'}>
            {label && (
                <span
                    title={`${label} ${note}`}
                    className={problem ? 'font-medium text-rose-600 dark:text-rose-400' : 'text-amber-600 dark:text-amber-400'}
                >
                    {compact ? <AlertTriangle className="h-3.5 w-3.5" aria-label={label} /> : label}
                </span>
            )}
            {botCan && row.can_upload && onUpload && (
                <button
                    type="button"
                    onClick={onUpload}
                    title={['Reverb', 'Etsy'].includes(uploadTo)
                        ? `The fetch laptop puts this number on the ${uploadTo} order and checks it there. ${uploadTo} then tells the buyer.`
                        : `The Tracking Bot uploads this number to the ${uploadTo} order and checks it there`}
                    className="inline-flex items-center gap-1 rounded px-1 py-0.5 font-medium text-accent-600 hover:bg-slate-100 dark:text-accent-400 dark:hover:bg-slate-800"
                >
                    <UploadCloud className="h-3 w-3" />
                    <span className={compact ? 'sr-only' : ''}>{problem ? 'Try again' : `Upload to ${uploadTo}`}</span>
                </button>
            )}
            {tick}
        </div>
    );
}

const CELL_STATUS = {
    not_shipped: { label: 'Not shipped', cls: 'bg-amber-50 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300' },
    failed: { label: "Couldn't read", cls: 'bg-rose-50 text-rose-700 dark:bg-rose-900/30 dark:text-rose-300' },
    cancelled: { label: 'Cancelled at the vendor', cls: 'bg-rose-50 text-rose-700 dark:bg-rose-900/30 dark:text-rose-300' },
    partly: { label: 'More packages to ship', cls: 'bg-amber-50 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300' },
};
const CELL_NOT_CHECKED = { label: 'Not checked yet', cls: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300' };

const withoutDate = (note) => (note || '').replace(/^\d{2}\/\d{2}\/\d{4} \d{2}:\d{2}: /, '');

/** The tracking state in words for the Sheet, as ``TrackingCell`` shows it. The first number has its own column there. */
export function trackingText(order) {
    const t = order?.tracking;
    if (!t) return '';
    if (t.pending) return t.run_state === 'waiting' ? 'Waiting for the Tracking Bot' : 'Getting tracking…';
    const current = t.current || [];
    if (!current.length) {
        if (order.purchase_check?.purchase_status !== 'purchased' && !order.is_history) return 'Not bought yet';
        const { label } = CELL_STATUS[t.status] || CELL_NOT_CHECKED;
        const why = t.status === 'failed' ? withoutDate(t.note) : '';
        return why ? `${label}: ${why}` : label;
    }
    const others = current.slice(1).map((r) => `${r.tracking_number}${r.carrier ? ` (${r.carrier})` : ''}`);
    return ['Has tracking', others.length ? `also ${others.join(', ')}` : '', t.status === 'partly' ? CELL_STATUS.partly.label : '']
        .filter(Boolean).join(' · ');
}

/** Get tracking / Enter tracking, always visible under the state (no hidden menu). */
function TrackingActions({ order, t, purchased, hasNumber, onGet, onReplace, compact }) {
    const canGet = t.can_get && onGet;
    const canEnter = purchased && !hasNumber && onReplace;
    if (!canGet && !canEnter) return null;
    return (
        <div className="flex flex-wrap items-center gap-1">
            {canGet && (
                <SmallButton title="The laptop reads the tracking from the vendor now" onClick={() => onGet(order)}>
                    <RefreshCw className="h-3 w-3" /> <span className={compact ? '@max-[14rem]/tracking:sr-only' : ''}>Get tracking</span>
                </SmallButton>
            )}
            {canEnter && (
                <SmallButton title="Type the tracking number yourself" onClick={() => onReplace(order, null)}>
                    <Pencil className="h-3 w-3" /> <span className={compact ? '@max-[14rem]/tracking:sr-only' : ''}>Enter tracking</span>
                </SmallButton>
            )}
        </div>
    );
}

export function TrackingCell({ order, onShowAll, onReplace, onGet, gettingId, onUpload, uploadingId, onMarkUploaded, markingUploadedId, trackingOnline = null, markButton = false }) {
    const compact = !!onShowAll;
    const t = order.tracking;
    if (!t) return <span className="text-xs text-slate-400">—</span>;
    const current = t.current || [];
    const replaced = t.replaced || [];
    const busy = gettingId === order.id || t.pending;
    const purchased = order.purchase_check?.purchase_status === 'purchased';
    const warning = nameWarning(t.note);
    const checked = shortTime(t.checked_at);

    if (busy) {
        if (t.run_state === 'waiting' && gettingId !== order.id) {
            const offline = trackingOnline === false;
            return (
                <span
                    className="inline-flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400"
                    title={offline ? 'The laptop that reads the tracking is off, or its bot is not running: it starts this when it is.' : (t.note || 'Queued; the Tracking Bot starts it shortly')}
                >
                    <Clock className="h-3.5 w-3.5" />
                    Waiting for the Tracking Bot{offline ? ' · bot offline' : ''}
                </span>
            );
        }
        return (
            <span className="inline-flex items-center gap-1.5 text-xs text-sky-600 dark:text-sky-400" title={t.note || ''}>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Getting tracking…
            </span>
        );
    }

    if (current.length === 0) {
        if (!purchased && !order.is_history) {
            return <span className="text-xs text-slate-500 dark:text-slate-400" title="Tracking comes after the order is bought">Not bought yet</span>;
        }
        const state = CELL_STATUS[t.status] || CELL_NOT_CHECKED;
        const tip = [t.note, checked ? `Checked ${checked}` : ''].filter(Boolean).join(' · ');
        const why = t.status === 'failed' ? withoutDate(t.note) : '';
        return (
            <div className="flex flex-col items-start gap-1">
                <span className={`inline-block max-w-full truncate rounded-full px-2 py-0.5 text-xs font-medium ${state.cls}`} title={`${state.label} ${tip}`}>
                    {state.label}
                </span>
                <Arrival arrival={t.arrival} className="pl-0.5" />
                {why && <p className="line-clamp-2 max-w-full text-xs text-slate-500 wrap-anywhere dark:text-slate-400" title={why}>{why}</p>}
                <TrackingActions order={order} t={t} purchased={purchased} hasNumber={false} compact={compact} onGet={onGet} onReplace={onReplace} />
            </div>
        );
    }

    return (
        <div className="min-w-0 space-y-1.5">
            {(compact ? current.slice(0, 1) : current).map((row) => (
                <div key={row.id}>
                    <div className="flex items-center gap-1">
                        <CopyChip value={row.tracking_number} />
                        {warning && (
                            <span title={warning} className="text-amber-500">
                                <AlertTriangle className="h-3.5 w-3.5" />
                            </span>
                        )}
                        {onReplace && (
                            <IconButton title="Replace tracking" onClick={() => onReplace(order, row)}>
                                <Pencil className="h-3.5 w-3.5" />
                            </IconButton>
                        )}
                        {compact && current.length > 1 && (
                            <button type="button" onClick={onShowAll} title={`Show all ${current.length} tracking numbers`}
                                className="shrink-0 rounded px-1 text-xs font-medium text-accent-600 hover:underline dark:text-accent-400">
                                +{current.length - 1}
                            </button>
                        )}
                        {compact && t.status === 'partly' && (
                            t.can_get && onGet ? (
                                <IconButton title="More packages to ship · Get tracking" onClick={() => onGet(order)}>
                                    <RefreshCw className="h-3.5 w-3.5 text-amber-500" />
                                </IconButton>
                            ) : <span title={CELL_STATUS.partly.label}><AlertTriangle className="h-3.5 w-3.5 text-amber-500" /></span>
                        )}
                    </div>
                    <div className={compact ? `mt-1 flex items-center gap-1.5 whitespace-nowrap ${markButton ? 'flex-wrap' : ''}` : 'mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1'}>
                    <p title={row.carrier || 'Carrier not shown'} className="flex min-w-0 items-center gap-1 pl-0.5 text-xs text-slate-500 dark:text-slate-400">
                        <span className="truncate">{row.carrier || 'Carrier not shown'}</span>
                        {row.source === 'user' && <span className="rounded bg-slate-100 px-1 text-xs dark:bg-slate-800">you</span>}
                        {replaced.length > 0 && row.source === 'user' && (
                            <span
                                className="inline-flex items-center"
                                title={`Replaced: ${replaced.map((r) => `${r.tracking_number}${r.carrier ? ` (${r.carrier})` : ''}`).join(', ')}`}
                            >
                                <History className="h-3 w-3" />
                            </span>
                        )}
                    </p>
                    <UploadStatus
                        compact={compact}
                        markButton={markButton}
                        row={row}
                        uploadTo={t.upload_to}
                        uploading={uploadingId === row.id}
                        onUpload={onUpload ? () => onUpload(order, row) : null}
                        onMarkUploaded={onMarkUploaded ? (v) => onMarkUploaded(order, row, v) : null}
                        marking={markingUploadedId === row.id}
                    />
                    </div>
                    <Arrival arrival={row.arrival} className="mt-0.5 block truncate pl-0.5" />
                </div>
            ))}
            {!compact && t.status === 'partly' && (
                <div className="flex flex-col items-start gap-1">
                    <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${CELL_STATUS.partly.cls}`} title={t.note || ''}>
                        {CELL_STATUS.partly.label}
                    </span>
                    <Arrival arrival={t.arrival} className="pl-0.5" />
                    <TrackingActions order={order} t={t} purchased={purchased} hasNumber onGet={onGet} onReplace={onReplace} />
                </div>
            )}
        </div>
    );
}

const DETAIL_STATUS = {
    queued: 'Waiting for the Tracking Bot',
    not_shipped: 'Not shipped yet',
    partly: 'Some packages not shipped yet',
    found: 'Tracking found',
    cancelled: 'Cancelled at the vendor',
    failed: "Couldn't read the tracking",
};

/** Order details (Shipping / tracking card): the vendor's tracking numbers, where each came from, history. */
export function TrackingDetails({ tracking, formatDate, onReplace, onUpload, uploadingId, onMarkUploaded, markingId, canEnter = false, markButton = false }) {
    const t = tracking;
    if (!t) return null;
    const current = t.current || [];
    const replaced = t.replaced || [];
    const warning = nameWarning(t.note);
    const status = t.pending ? DETAIL_STATUS.queued : DETAIL_STATUS[t.status] || 'Not checked yet';
    const note = withoutDate(t.note);
    return (
        <div className="mb-3">
            <p className="mb-1.5 text-xs font-medium text-slate-500 dark:text-slate-400">Vendor tracking (Tracking Bot)</p>
            {current.length > 0 ? (
                <ul className="space-y-1.5">
                    {current.map((row) => (
                        <li key={row.id} className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md bg-slate-50 px-2.5 py-1.5 dark:bg-slate-800/60">
                            <CopyChip value={row.tracking_number} />
                            <span className="text-slate-700 dark:text-slate-300">{row.carrier || 'Carrier not shown'}</span>
                            <Arrival arrival={row.arrival} />
                            <span className="text-xs text-slate-500 dark:text-slate-400">
                                {row.source === 'user' ? 'entered by you' : 'read by the Tracking Bot'}
                                {row.vendor_order_number ? ` · order ${row.vendor_order_number}` : ''}
                                {row.created_at ? ` · ${formatDate(row.created_at)}` : ''}
                            </span>
                            <UploadStatus
                                markButton={markButton}
                                row={row}
                                uploadTo={t.upload_to}
                                uploading={uploadingId === row.id}
                                onUpload={onUpload ? () => onUpload(row) : null}
                                onMarkUploaded={onMarkUploaded ? (v) => onMarkUploaded(row, v) : null}
                                marking={markingId === row.id}
                            />
                            {onReplace && (
                                <button
                                    type="button"
                                    onClick={() => onReplace(row)}
                                    className="ml-auto inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs font-medium text-accent-600 hover:bg-slate-100 dark:text-accent-400 dark:hover:bg-slate-800"
                                >
                                    <Pencil className="h-3 w-3" />
                                    Replace
                                </button>
                            )}
                        </li>
                    ))}
                </ul>
            ) : (
                <p className="flex flex-wrap items-center gap-2 text-slate-500 dark:text-slate-400">
                    No vendor tracking yet.
                    {canEnter && onReplace && (
                        <SmallButton title="Type the tracking number yourself" onClick={() => onReplace(null)}>
                            <Pencil className="h-3 w-3" /> Enter tracking
                        </SmallButton>
                    )}
                </p>
            )}
            {replaced.length > 0 && (
                <ul className="mt-1.5 space-y-0.5 text-xs text-slate-500 dark:text-slate-400">
                    {replaced.map((row) => (
                        <li key={row.id} className="flex items-center gap-1">
                            <History className="h-3 w-3" />
                            <span className="font-mono line-through">{row.tracking_number}</span>
                            {row.carrier ? ` (${row.carrier})` : ''}
                            {row.replaced_at ? ` · replaced ${formatDate(row.replaced_at)}` : ' · replaced'}
                        </li>
                    ))}
                </ul>
            )}
            {warning && (
                <p className="mt-1.5 flex items-center gap-1 text-xs text-amber-600 dark:text-amber-400">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                    {warning}
                </p>
            )}
            <p className="mt-1.5 text-xs text-slate-500 dark:text-slate-400">
                {status}
                {t.arrival?.first && <> · <Arrival arrival={t.arrival} /></>}
                {t.checked_at ? ` · last checked ${formatDate(t.checked_at)}` : ''}
                {note && !warning && t.status !== 'found' ? ` · ${note}` : ''}
            </p>
        </div>
    );
}

// The server sends only the bots that work for the selected store; 'fetch' is the store's own fetch laptop.
const BOTS = [['order', 'Order bot'], ['fetch', 'Fetch laptop'], ['tracking', 'Tracking Bot'], ['inventory', 'Inventory bot']];

function trackingRunText(run) {
    if (!run) return '';
    if (run.status === 'pending') return 'waiting for the Tracking Bot';
    if (run.status === 'running') return `running${run.laptop ? ` on ${run.laptop}` : ''}`;
    const when = shortTime(run.finished_at);
    if (run.status === 'finished') return `${run.found} found for ${run.orders} order${run.orders === 1 ? '' : 's'}${when ? ` · ${when}` : ''}`;
    return `${run.status}${run.error ? `: ${run.error}` : ''}${when ? ` · ${when}` : ''}`;
}

export function BotStatusLine({ bots, fetchText, trackingRun, fetchFailed = false, fetchWhen = '', fetchDetail = '' }) {
    const [showFetchError, setShowFetchError] = useState(false);
    return (
        <div className="space-y-2 wrap-anywhere">
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
                {bots && BOTS.filter(([key]) => bots[key]).map(([key, label]) => {
                    const b = bots[key];
                    const seen = shortTime(b.seen_at);
                    const title = b.online
                        ? `${label} online${b.laptop ? ` (${b.laptop})` : ''}`
                        : seen ? `${label} offline · last seen ${seen}${b.laptop ? ` (${b.laptop})` : ''}` : `${label} not seen yet`;
                    return (
                        <span
                            key={key}
                            title={title}
                            className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-2.5 py-1 dark:border-slate-700 dark:bg-slate-900"
                        >
                            <span className={`inline-block h-2 w-2 rounded-full ${b.online ? 'bg-emerald-500' : 'bg-slate-400 dark:bg-slate-600'}`} />
                            <span className="font-medium text-slate-700 dark:text-slate-300">{label}</span>
                            <span>{b.online ? 'online' : 'offline'}</span>
                        </span>
                    );
                })}
                {fetchFailed ? (
                    <button
                        type="button"
                        aria-expanded={showFetchError}
                        onClick={() => setShowFetchError((v) => !v)}
                        title={showFetchError ? 'Hide the error' : 'Show why the last fetch failed'}
                        className="inline-flex items-center gap-1.5 rounded-full border border-amber-200 bg-amber-50 px-2.5 py-1 font-medium text-amber-700 hover:bg-amber-100 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-300 dark:hover:bg-amber-900/40"
                    >
                        <AlertTriangle className="h-3 w-3" />
                        Last fetch failed{fetchWhen ? ` · ${fetchWhen}` : ''}
                    </button>
                ) : fetchText ? (
                    <span className="px-1">Last fetch: {fetchText}</span>
                ) : null}
                {trackingRun && <span className="px-1">Last tracking: {trackingRunText(trackingRun)}</span>}
            </div>
            {fetchFailed && showFetchError && (
                <div role="alert" className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span className="min-w-0 flex-1 break-words">{fetchDetail || 'The fetch failed. No details were saved.'}</span>
                    <button type="button" onClick={() => setShowFetchError(false)} className="shrink-0 font-medium hover:underline">
                        Hide
                    </button>
                </div>
            )}
        </div>
    );
}

// The carriers of the US stores, named as the bot and the marketplaces name them. "Others": the user writes the name.
const US_CARRIERS = ['USPS', 'UPS', 'FedEx'];
const OTHER_CARRIER = 'other';
const usCarrier = (name) => US_CARRIERS.find((c) => c.toLowerCase() === (name || '').replace(/\s+/g, '').toLowerCase());

/** ``usCarriers`` (US stores): the carrier is chosen from a list; else it is typed. And a tick for a number the user
 *  already put on the marketplace (``uploadTo``: its name). */
export function ReplaceTrackingModal({ open, order, tracking, loading, usCarriers = false, uploadTo = '', onClose, onSubmit }) {
    const [uploaded, setUploaded] = useState(false);
    const [number, setNumber] = useState('');
    const [carrier, setCarrier] = useState(''); // what is typed
    const [choice, setChoice] = useState(''); // what is chosen in the list
    const [justChose, setJustChose] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        setJustChose(false);
        if (!open) return;
        setNumber('');
        setUploaded(false);
        const known = usCarrier(tracking?.carrier);
        setChoice(known || (tracking?.carrier ? OTHER_CARRIER : ''));
        setCarrier(usCarriers && known ? '' : tracking?.carrier || '');
        setError('');
    }, [open, tracking, usCarriers]);

    if (!open) return null;

    const typed = !usCarriers || choice === OTHER_CARRIER;
    const submit = (e) => {
        e.preventDefault();
        if (!number.trim()) {
            setError('Enter the tracking number.');
            return;
        }
        if (usCarriers && !choice) {
            setError('Choose the carrier.');
            return;
        }
        if (usCarriers && typed && !carrier.trim()) {
            setError('Write the carrier name.');
            return;
        }
        onSubmit({ tracking_number: number.trim(), carrier: typed ? carrier.trim() : choice, tracking_id: tracking?.id || '', ...(uploaded ? { uploaded: true } : {}) });
    };

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div className="relative w-full max-w-md overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-700 dark:bg-slate-900">
                <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 dark:border-slate-700">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                        {tracking ? 'Replace tracking' : 'Enter tracking'} — {order?.invoice_number || order?.external_order_key}
                    </h2>
                    <button type="button" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={onClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>
                <form onSubmit={submit} className="space-y-4 px-6 py-4">
                    {error && (
                        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-800 dark:bg-rose-900/20 dark:text-rose-300">
                            {error}
                        </div>
                    )}
                    {tracking && (
                        <p className="text-sm text-slate-600 dark:text-slate-400">
                            Now: <span className="font-mono font-medium text-slate-900 dark:text-slate-100">{tracking.tracking_number}</span>
                            {tracking.carrier ? ` (${tracking.carrier})` : ''}. The old number is kept in the order&apos;s history.
                        </p>
                    )}
                    <Input label="Tracking number" value={number} onChange={(e) => setNumber(e.target.value)} autoFocus required />
                    {usCarriers && (
                        <Select
                            label="Carrier"
                            aria-label="Carrier"
                            value={choice}
                            onChange={(e) => { setChoice(e.target.value); setJustChose(true); setError(''); }}
                            options={[
                                { value: '', label: 'Select carrier' },
                                ...US_CARRIERS.map((c) => ({ value: c, label: c })),
                                { value: OTHER_CARRIER, label: 'Others' },
                            ]}
                        />
                    )}
                    {typed && (
                        <Input
                            label={usCarriers ? 'Carrier name' : 'Carrier'}
                            value={carrier}
                            onChange={(e) => setCarrier(e.target.value)}
                            placeholder={usCarriers ? 'Write the carrier name' : 'e.g. Australia Post'}
                            autoFocus={usCarriers && justChose}
                        />
                    )}
                    {usCarriers && (
                        <label className="flex cursor-pointer items-start gap-2 text-sm text-slate-700 dark:text-slate-300">
                            <input
                                type="checkbox"
                                className="mt-0.5 h-4 w-4 rounded border-slate-300 accent-accent-600"
                                checked={uploaded}
                                onChange={(e) => setUploaded(e.target.checked)}
                            />
                            <span>I already put this number on {uploadTo || 'the marketplace'}. The order becomes Completed.</span>
                        </label>
                    )}
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                        The Tracking Bot does not change a number you entered.
                    </p>
                    <div className="flex justify-end gap-2 pt-2">
                        <Button variant="secondary" type="button" onClick={onClose} disabled={loading}>
                            Cancel
                        </Button>
                        <Button variant="primary" type="submit" disabled={loading}>
                            {loading ? 'Saving…' : tracking ? 'Replace' : 'Save'}
                        </Button>
                    </div>
                </form>
            </div>
        </div>
    );
}


// US shops whose own fetch laptop uploads the tracking.
const FETCH_LAPTOP_SHOPS = ['reverb', 'etsy'];

/** Couriers for Upload tracking: what to pick on the marketplace for each carrier the vendor shows. */
export function CouriersModal({ open, storeId, onClose, onSaved }) {
    const [data, setData] = useState(null);
    const [values, setValues] = useState({});
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        if (!open || !storeId) return;
        setData(null);
        setError('');
        getTrackingCouriers(storeId)
            .then((res) => {
                setData(res.data);
                setValues(Object.fromEntries((res.data?.rows || []).map((r) => [r.carrier, r.courier || ''])));
            })
            .catch((err) => setError(err.response?.data?.detail || 'Could not load the couriers.'));
    }, [open, storeId]);

    if (!open) return null;
    const rows = data?.rows || [];
    const save = () => {
        setSaving(true);
        setError('');
        saveTrackingCouriers(storeId, rows.map((r) => ({ carrier: r.carrier, courier: values[r.carrier] || '' })))
            .then((res) => onSaved?.(res.data?.message || 'Couriers saved.'))
            .catch((err) => setError(err.response?.data?.detail || 'Could not save the couriers.'))
            .finally(() => setSaving(false));
    };
    return (
        <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div className="relative flex max-h-[90vh] w-full max-w-lg flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-700 dark:bg-slate-900">
                <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 dark:border-slate-700">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">Couriers{data?.label ? ` for ${data.label}` : ''}</h2>
                    <button type="button" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={onClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>
                <div className="space-y-3 overflow-y-auto px-6 py-4">
                    <p className="text-sm text-slate-600 dark:text-slate-400">
                        {FETCH_LAPTOP_SHOPS.includes(data?.marketplace) ? (
                            <>Grey names are used as they are. Type a name only for a carrier that {data.label} calls something
                                else, exactly as it is in {data.label}&apos;s list of carriers.</>
                        ) : (
                            <>Grey names come from the courier mapping file and are used as they are. Type a courier only to use
                                another one, exactly as it is in the {data?.label || 'marketplace'} courier list; clear it to go back to
                                the mapping file. &quot;Other: name&quot; picks Other and types the name in the Others box (Big W).</>
                        )}
                    </p>
                    {error && <p className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700 dark:border-rose-800 dark:bg-rose-900/20 dark:text-rose-300">{error}</p>}
                    {!data && !error && <p className="text-sm text-slate-500">Loading…</p>}
                    {rows.length > 0 && (
                        <table className="w-full text-sm">
                            <thead className="text-left text-xs uppercase text-slate-500 dark:text-slate-400">
                                <tr><th className="pb-2 font-medium">{FETCH_LAPTOP_SHOPS.includes(data.marketplace) ? 'Carrier' : 'Carrier on Amazon'}</th><th className="pb-2 font-medium">{data.label} courier</th></tr>
                            </thead>
                            <tbody>
                                {rows.map((r) => (
                                    <tr key={r.carrier} className="border-t border-slate-100 dark:border-slate-800">
                                        <td className="py-1.5 pr-3 text-slate-700 dark:text-slate-300">{r.carrier}</td>
                                        <td className="py-1.5">
                                            <div className="flex items-center gap-1.5">
                                                <input
                                                    value={values[r.carrier] || ''}
                                                    onChange={(e) => setValues((v) => ({ ...v, [r.carrier]: e.target.value }))}
                                                    placeholder={r.default || (r.not_on_marketplace ? `not on ${data.label}: not uploaded` : r.suggestion ? `e.g. ${r.suggestion}` : 'not uploaded')}
                                                    className="w-full rounded-md border border-slate-200 bg-white px-2 py-1 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
                                                />
                                                {r.suggestion && !values[r.carrier] && (
                                                    <button
                                                        type="button"
                                                        className="shrink-0 text-xs font-medium text-accent-600 hover:underline dark:text-accent-400"
                                                        onClick={() => setValues((v) => ({ ...v, [r.carrier]: r.suggestion }))}
                                                        title="Fill in the suggested name; check it is in the marketplace's list before saving"
                                                    >
                                                        Use {r.suggestion}
                                                    </button>
                                                )}
                                            </div>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    )}
                </div>
                <div className="flex justify-end gap-2 border-t border-slate-200 px-6 py-3 dark:border-slate-700">
                    <Button variant="secondary" onClick={onClose} disabled={saving}>Cancel</Button>
                    <Button variant="primary" onClick={save} disabled={saving || !rows.length}>{saving ? 'Saving…' : 'Save couriers'}</Button>
                </div>
            </div>
        </div>
    );
}

const SKIP_LABEL = { tba: 'TBA number', courier: 'No courier', name: 'Name differs', extra: 'Second number' };

/** Upload tracking: check what goes to the marketplace, then one job uploads all the ready numbers.
 *  ``worker``: the bot that uploads for this store. */
export function UploadTrackingModal({ open, storeId, orderIds = null, trackingOnline = null, worker = 'Tracking Bot', onClose, onQueued }) {
    const [plan, setPlan] = useState(null);
    const [error, setError] = useState('');
    const [sending, setSending] = useState(false);
    const [couriersOpen, setCouriersOpen] = useState(false);
    const [note, setNote] = useState('');

    const load = () => {
        setPlan(null);
        setError('');
        getUploadTrackingPlan(storeId)
            .then((res) => setPlan(res.data))
            .catch((err) => setError(err.response?.data?.detail || 'Could not load the tracking to upload.'));
    };
    useEffect(() => {
        if (open && storeId) {
            setNote('');
            load();
        }
    }, [open, storeId]); // eslint-disable-line react-hooks/exhaustive-deps

    if (!open) return null;
    // With the Vendor filter on, only the orders the page shows.
    const shown = orderIds ? new Set(orderIds) : null;
    const ready = (plan?.ready || []).filter((r) => !shown || shown.has(r.order_id));
    const skipped = (plan?.skipped || []).filter((r) => !shown || shown.has(r.order_id));
    const label = plan?.label || 'the marketplace';
    const confirm = () => {
        setSending(true);
        setError('');
        startUploadTracking(storeId, ready.map((r) => r.tracking_id))
            .then((res) => onQueued?.(res.data?.message || 'Uploading the tracking on the laptop.'))
            .catch((err) => setError(err.response?.data?.detail || 'Could not start the upload.'))
            .finally(() => setSending(false));
    };
    const section = 'mb-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400';
    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div className="relative flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-700 dark:bg-slate-900">
                <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 dark:border-slate-700">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">Upload tracking to {label}</h2>
                    <button type="button" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={onClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>
                <div className="space-y-4 overflow-y-auto px-6 py-4 text-sm">
                    {note && <p className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-900/20 dark:text-emerald-300">{note}</p>}
                    {error && <p className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-700 dark:border-rose-800 dark:bg-rose-900/20 dark:text-rose-300">{error}</p>}
                    {!plan && !error && <p className="text-slate-500">Loading…</p>}
                    {plan && (
                        <>
                            {FETCH_LAPTOP_SHOPS.includes(plan.marketplace) && ready.length > 0 && (
                                <p className="text-slate-600 dark:text-slate-300">
                                    The fetch laptop puts each number on its {label} order. {label} then marks the order as{' '}
                                    {plan.marketplace === 'etsy' ? 'completed' : 'shipped'} and emails the buyer, so check the list
                                    first: this cannot be taken back.
                                </p>
                            )}
                            <div>
                                <p className={section}>Ready to upload ({ready.length})</p>
                                {ready.length ? (
                                    <ul className="divide-y divide-slate-100 rounded-md border border-slate-200 dark:divide-slate-800 dark:border-slate-700">
                                        {ready.map((r) => (
                                            <li key={r.tracking_id} className="flex flex-wrap items-center gap-x-3 gap-y-0.5 px-3 py-1.5">
                                                <span className="w-28 font-medium text-slate-900 dark:text-slate-100">{r.invoice}</span>
                                                <span className="font-mono text-xs text-slate-700 dark:text-slate-300">{r.tracking_number}</span>
                                                <span className="ml-auto text-xs text-slate-500 dark:text-slate-400">
                                                    {r.carrier_name} → <span className="font-medium text-slate-700 dark:text-slate-200">{r.courier}</span>
                                                    {r.failed_before ? ' · failed before' : ''}
                                                </span>
                                            </li>
                                        ))}
                                    </ul>
                                ) : (
                                    <p className="text-slate-500 dark:text-slate-400">Nothing is ready to upload.</p>
                                )}
                            </div>
                            {skipped.length > 0 && (
                                <div>
                                    <p className={section}>Not uploaded ({skipped.length})</p>
                                    <ul className="divide-y divide-slate-100 rounded-md border border-slate-200 dark:divide-slate-800 dark:border-slate-700">
                                        {skipped.map((r) => (
                                            <li key={r.tracking_id} className="flex flex-wrap items-center gap-x-3 gap-y-0.5 px-3 py-1.5">
                                                <span className="w-28 font-medium text-slate-900 dark:text-slate-100">{r.invoice}</span>
                                                <span className="font-mono text-xs text-slate-700 dark:text-slate-300">{r.tracking_number}</span>
                                                <span className="ml-auto text-xs">
                                                    <span className={r.kind === 'courier' ? 'font-medium text-amber-600 dark:text-amber-400' : 'text-slate-500 dark:text-slate-400'}>
                                                        {SKIP_LABEL[r.kind] || 'Not uploaded'}
                                                    </span>
                                                    <span className="text-slate-500 dark:text-slate-400"> · {r.reason}</span>
                                                </span>
                                            </li>
                                        ))}
                                    </ul>
                                </div>
                            )}
                            {(plan.already > 0 || plan.uploading > 0) && (
                                <p className="text-xs text-slate-500 dark:text-slate-400">
                                    {plan.already > 0 ? `${plan.already} order(s) already on ${label}. ` : ''}
                                    {plan.uploading > 0 ? `${plan.uploading} order(s) being uploaded now.` : ''}
                                </p>
                            )}
                            {trackingOnline === false && (
                                <p className="text-xs text-amber-600 dark:text-amber-400">The {worker} is offline: the upload starts when its {worker === 'Tracking Bot' ? 'agent' : 'bot'} runs.</p>
                            )}
                        </>
                    )}
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 px-6 py-3 dark:border-slate-700">
                    <Button variant="secondary" size="sm" onClick={() => setCouriersOpen(true)}>Couriers</Button>
                    <div className="flex gap-2">
                        <Button variant="secondary" onClick={onClose} disabled={sending}>Cancel</Button>
                        <Button variant="primary" onClick={confirm} disabled={sending || !ready.length}>
                            <UploadCloud className="mr-1.5 h-4 w-4" />
                            {sending ? 'Sending…' : `Upload ${ready.length}`}
                        </Button>
                    </div>
                </div>
            </div>
            <CouriersModal
                open={couriersOpen}
                storeId={storeId}
                onClose={() => setCouriersOpen(false)}
                onSaved={(msg) => { setCouriersOpen(false); setNote(msg); load(); }}
            />
        </div>
    );
}
