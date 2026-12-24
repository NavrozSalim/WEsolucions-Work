import { useState } from 'react';
import { AlertTriangle, Download, Laptop, X } from 'lucide-react';
import Button from '../../components/ui/Button';
import ConfirmModal from '../../components/ui/ConfirmModal';
import { formatDateTime } from '../../utils/format';
import { downloadListingLaptopSetup, removeListingLaptop } from '../../services/autoBotService';

const MUTED = 'text-xs text-slate-500 dark:text-slate-400';

function laptopState(laptop) {
    if (!laptop) return { dot: 'bg-slate-300 dark:bg-slate-600', text: 'No laptop yet' };
    if (!laptop.started) return { dot: 'bg-amber-500', text: 'Setup file downloaded, laptop not started yet' };
    if (!laptop.online) {
        return { dot: 'bg-rose-500', text: `Offline${laptop.last_used_at ? `, last seen ${formatDateTime(laptop.last_used_at)}` : ''}` };
    }
    if (laptop.live?.waiting) return { dot: 'bg-amber-500', text: 'Needs you', waiting: laptop.live.waiting };
    if (laptop.job_label) {
        const { done = 0, total = 0 } = laptop.live || {};
        return { dot: 'bg-emerald-500', text: `Running ${laptop.job_label}${total ? `, ${done} of ${total}` : ''}` };
    }
    if (laptop.busy_with) return { dot: 'bg-emerald-500', text: `Online, working on ${laptop.busy_with} first` };
    return { dot: 'bg-emerald-500', text: 'Online, free' };
}

/** Auto Bot page: the laptop of each account, set up with one file to double-click. A laptop can run several accounts. */
export default function ListingLaptops({ accounts, canSetUp, onChanged, onError }) {
    const [busy, setBusy] = useState('');
    const [downloaded, setDownloaded] = useState('');
    const [confirm, setConfirm] = useState(null); // { kind: 'replace' | 'remove', row }

    const run = async (row, action, failText) => {
        setConfirm(null);
        setBusy(row.account);
        onError('');
        try {
            await action();
            await onChanged();
        } catch (err) {
            onError((err.isDownloadError && err.message) || err.response?.data?.error || err.response?.data?.detail || failText);
        } finally {
            setBusy('');
        }
    };
    const download = (row) => run(row, async () => {
        await downloadListingLaptopSetup(row.account);
        setDownloaded(row.account);
    }, 'Could not make the setup file.');
    const remove = (row) => run(row, () => removeListingLaptop(row.laptop.id), 'Could not remove the laptop.');

    return (
        <>
            {downloaded && (
                <div role="status" className="flex items-start gap-2 border-b border-slate-100 bg-accent-50 px-5 py-3 text-xs text-slate-700 dark:border-slate-800 dark:bg-accent-500/10 dark:text-slate-200">
                    <div className="flex-1">
                        <p className="font-medium">{downloaded} setup file downloaded</p>
                        <p className="mt-0.5">
                            Double-click it on the laptop that must run {downloaded}. That can be a laptop that already runs
                            other accounts: they stay, and each account keeps its own IP and sign-ins. If Windows shows a warning, click More info, then Run
                            anyway. Keep the file private: it connects that laptop to your account.
                        </p>
                    </div>
                    <button type="button" onClick={() => setDownloaded('')} className="shrink-0 opacity-70 hover:opacity-100" aria-label="Dismiss">
                        <X className="h-4 w-4" />
                    </button>
                </div>
            )}
            <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                {accounts.map((row) => {
                    const { laptop } = row;
                    const state = laptopState(laptop);
                    return (
                        <li key={row.account} className="flex items-center gap-3 px-5 py-2.5">
                            <div className="relative rounded-md bg-slate-100 p-2 dark:bg-slate-800">
                                <Laptop className="h-4 w-4 text-slate-600 dark:text-slate-300" aria-hidden />
                                <span className={`absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-white dark:ring-slate-900 ${state.dot}`} />
                            </div>
                            <div className="min-w-0 flex-1" title={laptop?.version ? `Bot version ${laptop.version}` : undefined}>
                                <p className="text-sm font-medium text-slate-900 dark:text-slate-100">{row.account}</p>
                                <p className={MUTED}>{state.text}</p>
                                {laptop?.shares_with?.length > 0 && (
                                    <p className={MUTED}>Same laptop as {laptop.shares_with.join(', ')}</p>
                                )}
                                {laptop?.missing?.length > 0 && (
                                    <p className={MUTED}>
                                        Not signed in to {laptop.missing.join(' and ')} yet. The bot asks for it when it starts.
                                    </p>
                                )}
                                {state.waiting && (
                                    <p className="mt-0.5 flex items-start gap-1 text-xs text-amber-700 dark:text-amber-300">
                                        <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden /> {state.waiting}
                                    </p>
                                )}
                            </div>
                            {canSetUp && (
                                <div className="flex shrink-0 items-center gap-1">
                                    <Button
                                        size="sm"
                                        variant="secondary"
                                        disabled={Boolean(busy)}
                                        onClick={() => (laptop ? setConfirm({ kind: 'replace', row }) : download(row))}
                                    >
                                        <Download className="mr-1 h-3.5 w-3.5" aria-hidden />
                                        {busy === row.account ? 'Please wait…' : laptop ? 'New setup' : 'Download setup'}
                                    </Button>
                                    {laptop && (
                                        <button
                                            type="button"
                                            disabled={Boolean(busy)}
                                            onClick={() => setConfirm({ kind: 'remove', row })}
                                            title={`Remove the ${row.account} laptop`}
                                            aria-label={`Remove the ${row.account} laptop`}
                                            className="rounded-lg p-1.5 text-slate-400 transition hover:bg-rose-50 hover:text-rose-600 disabled:opacity-50 dark:hover:bg-rose-900/30 dark:hover:text-rose-400"
                                        >
                                            <X className="h-4 w-4" />
                                        </button>
                                    )}
                                </div>
                            )}
                        </li>
                    );
                })}
            </ul>
            <ConfirmModal
                open={Boolean(confirm)}
                onClose={() => setConfirm(null)}
                onConfirm={() => (confirm.kind === 'replace' ? download(confirm.row) : remove(confirm.row))}
                title={confirm?.kind === 'replace' ? `New setup file for ${confirm.row.account}?` : `Remove the ${confirm?.row.account} laptop?`}
                message={confirm?.kind === 'replace'
                    ? `The laptop you have now stops taking ${confirm.row.account} jobs. Run the new file on the laptop you want to use.`
                    : `It stops taking ${confirm?.row.account} jobs. They wait until another laptop has this store set up.`}
                confirmLabel={confirm?.kind === 'replace' ? 'Download setup' : 'Remove'}
                variant={confirm?.kind === 'replace' ? 'primary' : 'danger'}
            />
        </>
    );
}
