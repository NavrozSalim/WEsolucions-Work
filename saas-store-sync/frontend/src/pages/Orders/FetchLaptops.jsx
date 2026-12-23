import { useCallback, useEffect, useState } from 'react';
import { Download } from 'lucide-react';
import Modal from '../../components/ui/Modal';
import ConfirmModal from '../../components/ui/ConfirmModal';
import Button from '../../components/ui/Button';
import { downloadLaptopSetup, getFetchLaptops, removeFetchLaptop } from '../../services/fetchLaptopService';

const POLL_MS = 10000;

function laptopState(laptop) {
    if (!laptop) return { dot: 'bg-slate-300 dark:bg-slate-600', text: 'No laptop yet' };
    if (laptop.busy_store) return { dot: 'bg-emerald-500', text: `Fetching ${laptop.busy_store}` };
    if (laptop.online) return { dot: 'bg-emerald-500', text: 'Online' };
    if (laptop.seen_at) return { dot: 'bg-rose-500', text: `Off. Last seen ${new Date(laptop.seen_at).toLocaleString()}` };
    return { dot: 'bg-amber-500', text: 'Setup file downloaded, laptop not started yet' };
}

/** Orders page: one laptop per US account that downloads its orders file. Set up with one file to double-click. */
export default function FetchLaptops({ open, onClose, onChanged }) {
    const [accounts, setAccounts] = useState(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState('');
    const [downloaded, setDownloaded] = useState('');
    const [confirm, setConfirm] = useState(null); // { kind: 'replace' | 'remove', row }

    const load = useCallback(() => getFetchLaptops()
        .then((rows) => { setAccounts(rows); setError(''); })
        .catch((err) => setError(err.response?.data?.detail || 'Could not load the laptops.')), []);

    useEffect(() => {
        if (!open) return undefined;
        setDownloaded('');
        load();
        const timer = setInterval(load, POLL_MS);
        return () => clearInterval(timer);
    }, [open, load]);

    const run = async (row, action, failText) => {
        setConfirm(null);
        setBusy(row.account);
        setError('');
        try {
            await action();
            await load();
            onChanged?.();
        } catch (err) {
            setError((err.isDownloadError && err.message) || err.response?.data?.detail || failText);
        } finally {
            setBusy('');
        }
    };
    const download = (row) => run(row, async () => {
        await downloadLaptopSetup(row.account);
        setDownloaded(row.account);
    }, 'Could not make the setup file.');
    const remove = (row) => run(row, () => removeFetchLaptop(row.laptop.id), 'Could not remove the laptop.');

    if (confirm) {
        const { kind, row } = confirm;
        return (
            <ConfirmModal
                open={open}
                onClose={() => setConfirm(null)}
                onConfirm={() => (kind === 'replace' ? download(row) : remove(row))}
                title={kind === 'replace' ? `New setup file for ${row.account}?` : `Remove the ${row.account} laptop?`}
                message={kind === 'replace'
                    ? `The ${row.account} laptop you have now stops fetching. Run the new file on the laptop you want to use.`
                    : `It stops fetching ${row.account} orders. Orders already in the app stay.`}
                confirmLabel={kind === 'replace' ? 'Download setup' : 'Remove'}
                variant={kind === 'replace' ? 'primary' : 'danger'}
            />
        );
    }

    return (
        <Modal open={open} onClose={onClose} title="Fetch laptops">
            <div className="max-h-[65vh] space-y-4 overflow-y-auto">
                <p className="text-sm text-slate-600 dark:text-slate-400">
                    Each account has its own laptop. It downloads that account&apos;s orders when you click Fetch. It never buys.
                </p>
                {error && <p role="alert" className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
                {downloaded && (
                    <div role="status" className="rounded-lg bg-accent-50 px-3 py-2 text-sm text-slate-700 dark:bg-accent-500/10 dark:text-slate-200">
                        <p className="font-medium">{downloaded} setup file downloaded</p>
                        <p className="mt-0.5">
                            On the {downloaded} laptop, double-click the file. If Windows shows a warning, click More info,
                            then Run anyway. Keep the file private: it connects that laptop to your account.
                        </p>
                    </div>
                )}
                {accounts === null && !error && <p className="text-sm text-slate-500 dark:text-slate-400">Loading…</p>}
                {accounts?.length === 0 && (
                    <p className="text-sm text-slate-500 dark:text-slate-400">
                        No US Reverb or Etsy store with an Auto buying vendor yet. Choose one on the store&apos;s Auto Purchasing step.
                    </p>
                )}
                {accounts?.length > 0 && (
                    <ul className="divide-y divide-slate-200 dark:divide-slate-700">
                        {accounts.map((row) => {
                            const state = laptopState(row.laptop);
                            const waiting = row.stores.filter((s) => !s.can_fetch).map((s) => s.name);
                            const details = [
                                row.laptop?.shop && `Reverb shop ${row.laptop.shop}`,
                                row.laptop?.profile && `Chrome profile ${row.laptop.profile}`,
                            ].filter(Boolean).join(' · ');
                            return (
                                <li key={row.account} className="py-3 first:pt-0 last:pb-0">
                                    <div className="flex items-start justify-between gap-3">
                                        <div className="min-w-0">
                                            <p className="font-medium text-slate-900 dark:text-slate-100">{row.account}</p>
                                            <p className="flex items-center gap-1.5 text-sm text-slate-600 dark:text-slate-400">
                                                <span className={`h-2 w-2 shrink-0 rounded-full ${state.dot}`} aria-hidden="true" />
                                                {state.text}
                                            </p>
                                            {details && <p className="wrap-break-word text-xs text-slate-500 dark:text-slate-400">{details}</p>}
                                            {waiting.length > 0 && (
                                                <p className="text-xs text-slate-500 dark:text-slate-400">
                                                    {waiting.join(', ')}: Etsy fetch is not ready yet, use Upload orders.
                                                </p>
                                            )}
                                        </div>
                                        <div className="flex shrink-0 flex-col items-end gap-1">
                                            <Button
                                                size="sm"
                                                variant={row.laptop ? 'secondary' : 'primary'}
                                                disabled={!!busy}
                                                onClick={() => (row.laptop ? setConfirm({ kind: 'replace', row }) : download(row))}
                                            >
                                                <Download className="h-4 w-4" />
                                                {busy === row.account ? 'Please wait…' : row.laptop ? 'New setup file' : 'Download setup'}
                                            </Button>
                                            {row.laptop && (
                                                <button
                                                    type="button"
                                                    className="px-1 text-xs text-slate-500 hover:text-rose-600 dark:text-slate-400 dark:hover:text-rose-400"
                                                    disabled={!!busy}
                                                    onClick={() => setConfirm({ kind: 'remove', row })}
                                                >
                                                    Remove
                                                </button>
                                            )}
                                        </div>
                                    </div>
                                </li>
                            );
                        })}
                    </ul>
                )}
            </div>
        </Modal>
    );
}
