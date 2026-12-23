import { useCallback, useEffect, useState } from 'react';
import { Download } from 'lucide-react';
import Modal from '../../components/ui/Modal';
import ConfirmModal from '../../components/ui/ConfirmModal';
import Button from '../../components/ui/Button';
import { downloadBuyingLaptopSetup, getBuyingLaptop, removeBuyingLaptop } from '../../services/buyingLaptopService';

const POLL_MS = 10000;
const SHOPS = { amazon: 'Amazon US', ebay: 'eBay US' };

function laptopState(laptop) {
    if (!laptop) return { dot: 'bg-slate-300 dark:bg-slate-600', text: 'Not set up with one click yet' };
    if (laptop.busy_store) return { dot: 'bg-emerald-500', text: `Working on an order of ${laptop.busy_store}` };
    if (laptop.online) return { dot: 'bg-emerald-500', text: 'Online' };
    if (laptop.seen_at) return { dot: 'bg-rose-500', text: `Off. Last seen ${new Date(laptop.seen_at).toLocaleString()}` };
    return { dot: 'bg-amber-500', text: 'Setup file downloaded, laptop not started yet' };
}

function Warning({ children }) {
    return (
        <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-500/10 dark:text-amber-200">
            {children}
        </p>
    );
}

/** Orders page of a US store: the one laptop that buys the orders of every US store. Set up with one file. */
export default function BuyingLaptop({ open, storeId, onClose }) {
    const [data, setData] = useState(null);
    const [loadError, setLoadError] = useState('');
    const [actionError, setActionError] = useState(''); // stays until the next click, not until the next refresh
    const [busy, setBusy] = useState(false);
    const [downloaded, setDownloaded] = useState(false);
    const [confirm, setConfirm] = useState(''); // 'replace' | 'remove'

    const load = useCallback(() => getBuyingLaptop(storeId)
        .then((res) => { setData(res); setLoadError(''); })
        .catch((err) => setLoadError(err.response?.data?.detail || 'Could not load the buying laptop.')), [storeId]);

    useEffect(() => {
        if (!open || !storeId) return undefined;
        setData(null);
        setDownloaded(false);
        setConfirm('');
        setLoadError('');
        setActionError('');
        load();
        const timer = setInterval(load, POLL_MS);
        return () => clearInterval(timer);
    }, [open, storeId, load]);

    const run = async (action, failText) => {
        setConfirm('');
        setBusy(true);
        setActionError('');
        try {
            await action();
            await load();
        } catch (err) {
            setActionError((err.isDownloadError && err.message) || err.response?.data?.detail || failText);
        } finally {
            setBusy(false);
        }
    };
    const download = () => run(async () => {
        await downloadBuyingLaptopSetup(storeId);
        setDownloaded(true);
    }, 'Could not make the setup file.');
    const remove = () => run(() => removeBuyingLaptop(storeId), 'Could not remove the laptop.');

    if (confirm) {
        const replace = confirm === 'replace';
        return (
            <ConfirmModal
                open={open}
                onClose={() => setConfirm('')}
                onConfirm={replace ? download : remove}
                title={replace ? 'New setup file for the buying laptop?' : 'Remove the buying laptop?'}
                message={replace
                    ? 'The buying laptop you have now stops buying. Run the new file on the laptop you want to use.'
                    : 'It stops buying US orders. Orders already bought stay in the app.'}
                confirmLabel={replace ? 'Download setup' : 'Remove'}
                variant={replace ? 'primary' : 'danger'}
            />
        );
    }

    const error = actionError || loadError;
    const laptop = data?.laptop || null;
    const state = laptopState(laptop);
    const stores = data?.stores || [];
    const noCard = stores.filter((s) => s.has_card === false).map((s) => s.name);
    const others = (data?.others || []).filter((o) => o.online).map((o) => o.label);

    return (
        <Modal open={open} onClose={onClose} title="US buying laptop">
            <div className="space-y-4">
                <p className="text-sm text-slate-600 dark:text-slate-400">
                    One laptop buys the orders of all your US stores after you click Process, or at the ordering times you
                    set. Fetching stays on each account&apos;s own fetch laptop.
                </p>
                {error && <p role="alert" className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
                {downloaded && (
                    <div role="status" className="rounded-lg bg-accent-50 px-3 py-2 text-sm text-slate-700 dark:bg-accent-500/10 dark:text-slate-200">
                        <p className="font-medium">Setup file downloaded</p>
                        <p className="mt-0.5">
                            On the buying laptop, double-click the file. If Windows shows a warning, click More info, then
                            Run anyway. It asks for the last 4 digits of each store&apos;s card, then you sign in to the
                            shops. Keep the file private: it connects that laptop to your account.
                        </p>
                    </div>
                )}
                {!data && !error && <p className="text-sm text-slate-500 dark:text-slate-400">Loading…</p>}
                {data && (
                    <>
                        <p className="flex items-center gap-1.5 text-sm font-medium text-slate-900 dark:text-slate-100">
                            <span className={`h-2 w-2 shrink-0 rounded-full ${state.dot}`} aria-hidden="true" />
                            {state.text}
                        </p>
                        {others.length > 0 && (
                            <Warning>
                                {laptop
                                    ? `Another order bot also takes US orders: ${others.join(', ')}. Close its window, so only one laptop buys.`
                                    : `Set up by hand and running now: ${others.join(', ')}. Close its window before you start the new one, so only one laptop buys.`}
                            </Warning>
                        )}
                        {noCard.length > 0 && (
                            <Warning>
                                No card on the laptop yet for {noCard.join(', ')}. Nothing is bought for{' '}
                                {noCard.length === 1 ? 'this store' : 'these stores'}. On the laptop, open &quot;US order bot
                                settings&quot; on the desktop to add it.
                            </Warning>
                        )}
                        {data.missing_accounts.length > 0 && (
                            <Warning>
                                No purchase account in the app for{' '}
                                {data.missing_accounts.map((m) => `${m.store} (${m.vendor})`).join(', ')}. Add it in Store
                                Settings, Auto Purchasing, before you set up the laptop.
                            </Warning>
                        )}
                        <dl className="space-y-3 text-sm">
                            <div>
                                <dt className="text-slate-500 dark:text-slate-400">Buys for</dt>
                                <dd className="mt-0.5 wrap-break-word text-slate-900 dark:text-slate-100">
                                    {stores.map((s) => s.name).join(', ')}
                                </dd>
                            </div>
                            {data.accounts.length > 0 && (
                                <div>
                                    <dt className="text-slate-500 dark:text-slate-400">Buys with</dt>
                                    {data.accounts.map((a) => (
                                        <dd key={a.name} className="mt-0.5 wrap-break-word text-slate-900 dark:text-slate-100">
                                            {a.name}
                                            <span className="text-slate-500 dark:text-slate-400">
                                                {' '}({[SHOPS[a.vendor] !== a.name && SHOPS[a.vendor], a.email, a.stores.join(', ')]
                                                    .filter(Boolean).join(' · ')})
                                            </span>
                                        </dd>
                                    ))}
                                </div>
                            )}
                        </dl>
                        <div className="flex flex-wrap items-center justify-end gap-2">
                            {laptop && (
                                <Button variant="ghost" disabled={busy} onClick={() => setConfirm('remove')}>Remove</Button>
                            )}
                            <Button
                                variant={laptop ? 'secondary' : 'primary'}
                                disabled={busy}
                                onClick={() => (laptop ? setConfirm('replace') : download())}
                            >
                                <Download className="h-4 w-4" />
                                {busy ? 'Please wait…' : laptop ? 'New setup file' : 'Download setup'}
                            </Button>
                        </div>
                    </>
                )}
            </div>
        </Modal>
    );
}
