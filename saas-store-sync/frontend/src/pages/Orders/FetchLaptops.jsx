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

/** Orders page: the laptop that downloads the open store's orders file. Set up with one file to double-click.
 *  A Reverb store and its Etsy store (WMS, WMS-ETSY) share one account and one laptop. One laptop can hold several
 *  accounts: the setup file of each is run on it. */
export default function FetchLaptops({ open, storeName, onClose, onChanged }) {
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

    const row = accounts?.find((a) => a.stores.some((s) => s.name === storeName)) || null;
    const laptop = row?.laptop || null;
    const state = laptopState(laptop);
    const details = [
        laptop?.shop && `Reverb shop ${laptop.shop}`,
        laptop?.profile && `Chrome profile ${laptop.profile}`,
    ].filter(Boolean).join(' · ');
    const working = busy === row?.account;

    return (
        <Modal open={open} onClose={onClose} title={`${row?.account || storeName} fetch laptop`}>
            <div className="space-y-4">
                <p className="text-sm text-slate-600 dark:text-slate-400">
                    This laptop downloads the {row?.account || storeName} orders when you click Fetch, and puts tracking numbers
                    on Reverb and Etsy when you click Upload. It never buys.
                    One laptop can fetch for several accounts: run the setup file of each account on it. Each account
                    keeps its own Chrome profile and SoftEther connection (IP), and they fetch one at a time.
                </p>
                {error && <p role="alert" className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
                {downloaded && downloaded === row?.account && (
                    <div role="status" className="rounded-lg bg-accent-50 px-3 py-2 text-sm text-slate-700 dark:bg-accent-500/10 dark:text-slate-200">
                        <p className="font-medium">{downloaded} setup file downloaded</p>
                        <p className="mt-0.5">
                            On the laptop that fetches for {downloaded}, double-click the file. If Windows shows a warning,
                            click More info, then Run anyway. If the laptop already fetches for another account, setup
                            asks to add {downloaded} to it. Keep the file private: it connects that laptop to your account.
                        </p>
                    </div>
                )}
                {accounts === null && !error && <p className="text-sm text-slate-500 dark:text-slate-400">Loading…</p>}
                {accounts !== null && !row && (
                    <p className="text-sm text-slate-500 dark:text-slate-400">
                        {storeName} needs an Auto buying vendor first. Choose one on the store&apos;s Auto Purchasing step.
                    </p>
                )}
                {row && (
                    <>
                        <div>
                            <p className="flex items-center gap-1.5 text-sm font-medium text-slate-900 dark:text-slate-100">
                                <span className={`h-2 w-2 shrink-0 rounded-full ${state.dot}`} aria-hidden="true" />
                                {state.text}
                            </p>
                            {details && <p className="mt-1 wrap-break-word text-xs text-slate-500 dark:text-slate-400">{details}</p>}
                        </div>
                        <div className="flex flex-wrap items-center justify-end gap-2">
                            {laptop && (
                                <Button variant="ghost" disabled={!!busy} onClick={() => setConfirm({ kind: 'remove', row })}>
                                    Remove
                                </Button>
                            )}
                            <Button
                                variant={laptop ? 'secondary' : 'primary'}
                                disabled={!!busy}
                                onClick={() => (laptop ? setConfirm({ kind: 'replace', row }) : download(row))}
                            >
                                <Download className="h-4 w-4" />
                                {working ? 'Please wait…' : laptop ? 'New setup file' : 'Download setup'}
                            </Button>
                        </div>
                    </>
                )}
            </div>
        </Modal>
    );
}
