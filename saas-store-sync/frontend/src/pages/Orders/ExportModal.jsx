import { useState } from 'react';
import { FileDown } from 'lucide-react';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';
import Modal from '../../components/ui/Modal';
import Select from '../../components/ui/Select';

/** Export Excel: which days (order date) and which status go into the file. Days are 'YYYY-MM-DD' text; '' = no limit. */

/** Today where the store sells (US: New York, AU: Sydney), whatever the clock of this computer says. */
export function storeToday(timeZone, now = new Date()) {
    try {
        const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US', {
            timeZone: timeZone || undefined, year: 'numeric', month: '2-digit', day: '2-digit',
        }).formatToParts(now).map((p) => [p.type, p.value]));
        return `${parts.year}-${parts.month}-${parts.day}`;
    } catch {
        return now.toISOString().slice(0, 10);
    }
}

/** The quick choices, counted from ``today``. */
export function dayChoices(today) {
    const [year, month, day] = today.split('-').map(Number);
    const at = (y, m, d) => new Date(Date.UTC(y, m - 1, d)).toISOString().slice(0, 10);
    const yesterday = at(year, month, day - 1);
    return [
        { key: 'all', label: 'All dates', from: '', to: '' },
        { key: 'today', label: 'Today', from: today, to: today },
        { key: 'yesterday', label: 'Yesterday', from: yesterday, to: yesterday },
        { key: 'week', label: 'Last 7 days', from: at(year, month, day - 6), to: today },
        { key: 'month', label: 'This month', from: at(year, month, 1), to: today },
        { key: 'last_month', label: 'Last month', from: at(year, month - 1, 1), to: at(year, month, 0) },
    ];
}

function dayText(day) {
    const [y, m, d] = day.split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

function daysText(from, to) {
    if (from && to) return from === to ? dayText(from) : `${dayText(from)} to ${dayText(to)}`;
    if (from) return `from ${dayText(from)}`;
    return to ? `until ${dayText(to)}` : 'all dates';
}

export default function ExportModal({ store, statusOptions, initialStatus = 'all', onExport, onDone, onClose }) {
    const [today] = useState(() => storeToday(store.timezone));
    const [days, setDays] = useState({ key: 'all', from: '', to: '' });
    const [status, setStatus] = useState(initialStatus || 'all');
    const [working, setWorking] = useState(false);
    const [error, setError] = useState('');

    const salesSheet = ['reverb', 'etsy'].includes((store.marketplace_code || '').toLowerCase());
    const wrongWay = Boolean(days.from && days.to && days.from > days.to);
    const place = { 'America/New_York': 'New York', 'Australia/Sydney': 'Sydney' }[store.timezone];

    const choose = (next) => {
        setDays((prev) => ({ ...prev, ...next }));
        setError('');
    };
    const close = () => { if (!working) onClose(); };
    const submit = (e) => {
        e.preventDefault();
        if (working || wrongWay) return;
        setWorking(true);
        setError('');
        onExport({ status, dateFrom: days.from, dateTo: days.to })
            .then(() => {
                const chosen = status === 'all' ? '' : `, status “${statusOptions.find((o) => o.value === status)?.label || status}”`;
                onDone(`${daysText(days.from, days.to)}${chosen}`);
            })
            .catch((err) => {
                setError(err.message || 'The Excel file could not be made.');
                setWorking(false);
            });
    };

    return (
        <Modal open onClose={close} title="Export Excel">
            <form onSubmit={submit} className="space-y-4">
                <div>
                    <p className="mb-1.5 text-sm font-medium text-slate-700 dark:text-slate-300">Order date</p>
                    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3" role="group" aria-label="Order date">
                        {dayChoices(today).map(({ key, label, from, to }) => (
                            <button
                                key={key}
                                type="button"
                                aria-pressed={days.key === key}
                                onClick={() => choose({ key, from, to })}
                                className={`rounded-lg border px-3 py-2 text-sm font-medium transition-colors ${days.key === key
                                    ? 'border-accent-500 bg-accent-50 text-accent-700 dark:bg-accent-500/15 dark:text-accent-200'
                                    : 'border-slate-200 text-slate-700 hover:bg-slate-50 dark:border-slate-600 dark:text-slate-200 dark:hover:bg-slate-800'}`}
                            >
                                {label}
                            </button>
                        ))}
                    </div>
                </div>
                <div className="grid grid-cols-2 gap-3">
                    <Input
                        label="From"
                        aria-label="From"
                        type="date"
                        value={days.from}
                        onChange={(e) => choose({ key: '', from: e.target.value })}
                    />
                    <Input
                        label="To"
                        aria-label="To"
                        type="date"
                        value={days.to}
                        onChange={(e) => choose({ key: '', to: e.target.value })}
                    />
                </div>
                <Select
                    label="Status"
                    aria-label="Status"
                    value={status}
                    onChange={(e) => { setStatus(e.target.value); setError(''); }}
                    options={statusOptions}
                />
                {wrongWay || error ? (
                    <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700 dark:border-rose-800 dark:bg-rose-900/20 dark:text-rose-300">
                        {wrongWay ? 'The first day is after the last day.' : error}
                    </p>
                ) : (
                    <p className="text-xs leading-relaxed text-slate-500 dark:text-slate-400">
                        Both days are included. Today is {dayText(today)}{place ? ` in the store’s time (${place})` : ''}.
                        {salesSheet && ' The file has one sheet per month.'}
                    </p>
                )}
                <div className="flex justify-end gap-2 pt-1">
                    <Button variant="secondary" onClick={close} disabled={working}>Cancel</Button>
                    <Button type="submit" disabled={working || wrongWay}>
                        <FileDown className="h-4 w-4" />
                        {working ? 'Making the file…' : 'Download Excel'}
                    </Button>
                </div>
            </form>
        </Modal>
    );
}
