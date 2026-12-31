import { useCallback, useEffect, useState } from 'react';
import { Download, Plus } from 'lucide-react';
import Modal from '../../components/ui/Modal';
import ConfirmModal from '../../components/ui/ConfirmModal';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';
import {
    addBuyingLaptop, downloadBuyingLaptopSetup, getBuyingLaptops, removeBuyingLaptop, setBuyingLaptopStores,
} from '../../services/buyingLaptopService';

const POLL_MS = 10000;
const SHOPS = { amazon: 'Amazon US', ebay: 'eBay US' };

function laptopState(laptop) {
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

function LaptopCard({ laptop, busy, onStores, onSetup, onRemove }) {
    const state = laptopState(laptop);
    const noCard = laptop.stores.filter((s) => s.has_card === false).map((s) => s.name);
    return (
        <section className="space-y-3 rounded-lg border border-slate-200 p-4 dark:border-slate-700" aria-label={laptop.label}>
            <div>
                <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{laptop.label}</h3>
                <p className="mt-0.5 flex items-center gap-1.5 text-sm text-slate-600 dark:text-slate-300">
                    <span className={`h-2 w-2 shrink-0 rounded-full ${state.dot}`} aria-hidden="true" />
                    {state.text}
                </p>
            </div>
            <dl className="space-y-2 text-sm">
                <div>
                    <dt className="text-slate-500 dark:text-slate-400">Buys for</dt>
                    <dd className="mt-0.5 wrap-break-word text-slate-900 dark:text-slate-100">
                        {laptop.stores.map((s) => s.name).join(', ') || 'No store'}
                        {laptop.takes_the_rest && (
                            <span className="text-slate-500 dark:text-slate-400"> (every US store without another laptop)</span>
                        )}
                    </dd>
                </div>
                {laptop.accounts.length > 0 && (
                    <div>
                        <dt className="text-slate-500 dark:text-slate-400">Buys with</dt>
                        {laptop.accounts.map((a) => (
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
            {noCard.length > 0 && (
                <Warning>
                    No card on this laptop yet for {noCard.join(', ')}. Nothing is bought for{' '}
                    {noCard.length === 1 ? 'this store' : 'these stores'}. On the laptop, open &quot;US order bot
                    settings&quot; on the desktop to add it.
                </Warning>
            )}
            <div className="flex flex-wrap items-center justify-end gap-2">
                <Button size="sm" variant="ghost" disabled={busy} onClick={onRemove}>Remove</Button>
                <Button size="sm" variant="secondary" disabled={busy} onClick={onStores}>Change stores</Button>
                <Button size="sm" variant="secondary" disabled={busy} onClick={onSetup}>New setup file</Button>
            </div>
        </section>
    );
}

/** Which stores a laptop buys for. ``laptop``: null for a new one, which also gets a name. */
function StoresForm({ laptop, data, busy, onSave, onBack }) {
    const first = !laptop && data.laptops.length === 0;
    const [name, setName] = useState(first ? 'US' : '');
    const [picked, setPicked] = useState(() => new Set(laptop ? laptop.stores.map((s) => s.name) : first ? data.stores : []));
    const laptopOf = (store) => data.laptops.find((l) => l.id !== laptop?.id && l.stores.some((s) => s.name === store));
    const toggle = (store) => setPicked((now) => {
        const next = new Set(now);
        if (!next.delete(store)) next.add(store);
        return next;
    });
    const submit = (e) => {
        e.preventDefault();
        onSave(name.trim(), data.stores.filter((s) => picked.has(s)));
    };
    return (
        <form onSubmit={submit} className="space-y-4">
            {!laptop && (
                <Input
                    label="Name of the laptop"
                    placeholder="For example AMH"
                    maxLength={40}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    aria-label="Name of the laptop"
                />
            )}
            <fieldset>
                <legend className="text-sm font-medium text-slate-700 dark:text-slate-300">
                    Which stores does {laptop ? 'this laptop' : 'it'} buy for?
                </legend>
                <div className="mt-2 divide-y divide-slate-100 rounded-lg border border-slate-200 dark:divide-slate-800 dark:border-slate-700">
                    {data.stores.map((store) => {
                        const other = laptopOf(store);
                        return (
                            <label key={store} className="flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-slate-50 dark:hover:bg-slate-800/50">
                                <input
                                    type="checkbox"
                                    checked={picked.has(store)}
                                    onChange={() => toggle(store)}
                                    className="h-4 w-4 shrink-0 accent-accent-600"
                                />
                                <span className="min-w-0 wrap-break-word text-slate-900 dark:text-slate-100">{store}</span>
                                {other && (
                                    <span className="ml-auto shrink-0 text-xs text-slate-500 dark:text-slate-400">
                                        {picked.has(store) ? `moves from ${other.name}` : `now ${other.name}`}
                                    </span>
                                )}
                            </label>
                        );
                    })}
                </div>
                <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                    A Reverb store and its Etsy store belong on the same laptop when they buy with the same account.
                    One laptop can also buy for stores in Chrome and stores in Edge: tick them all here, and its setup asks
                    for each store which browser and profile it buys in. Stores with another login get a purchase
                    account of their own by themselves.
                </p>
            </fieldset>
            <div className="flex flex-wrap items-center justify-end gap-2">
                <Button type="button" variant="ghost" disabled={busy} onClick={onBack}>Back</Button>
                <Button type="submit" disabled={busy || picked.size === 0 || (!laptop && !name.trim())}>
                    {!laptop && <Download className="h-4 w-4" />}
                    {busy ? 'Please wait…' : laptop ? 'Save stores' : 'Download setup'}
                </Button>
            </div>
        </form>
    );
}

/** Orders page of a US store: the laptops that buy the orders of the US stores, each for its own stores. */
export default function BuyingLaptop({ open, storeId, onClose }) {
    const [data, setData] = useState(null);
    const [loadError, setLoadError] = useState('');
    const [actionError, setActionError] = useState(''); // stays until the next click, not until the next refresh
    const [busy, setBusy] = useState(false);
    const [note, setNote] = useState(null); // { title, text } after a click that worked
    const [form, setForm] = useState(null); // { laptop }: null for a new one
    const [confirm, setConfirm] = useState(null); // { kind: 'replace' | 'remove', laptop }

    const load = useCallback(() => getBuyingLaptops(storeId)
        .then((res) => { setData(res); setLoadError(''); })
        .catch((err) => setLoadError(err.response?.data?.detail || 'Could not load the buying laptops.')), [storeId]);

    useEffect(() => {
        if (!open || !storeId) return undefined;
        setData(null);
        setNote(null);
        setForm(null);
        setConfirm(null);
        setLoadError('');
        setActionError('');
        load();
        const timer = setInterval(load, POLL_MS);
        return () => clearInterval(timer);
    }, [open, storeId, load]);

    const run = async (action, failText) => {
        setConfirm(null);
        setBusy(true);
        setNote(null);
        setActionError('');
        try {
            setNote((await action()) || null);
            setForm(null);
            await load();
        } catch (err) {
            setActionError((err.isDownloadError && err.message) || err.response?.data?.detail || failText);
        } finally {
            setBusy(false);
        }
    };
    const setupNote = (name) => ({
        title: `${name} setup file downloaded`,
        text: `On the ${name} buying laptop, double-click the file. If Windows shows a warning, click More info, then Run `
            + "anyway. It asks for the last 4 digits of each store's card and for the SoftEther connection (IP), then you "
            + 'sign in to the shops. Keep the file private: it connects that laptop to your account.',
    });
    const newSetup = (laptop) => run(async () => {
        await downloadBuyingLaptopSetup(storeId, laptop.id);
        return setupNote(laptop.name);
    }, 'Could not make the setup file.');
    const remove = (laptop) => run(() => removeBuyingLaptop(storeId, laptop.id).then(() => null), 'Could not remove the laptop.');
    const save = (name, stores) => {
        const { laptop } = form;
        if (!laptop) {
            run(async () => {
                await addBuyingLaptop(storeId, name, stores);
                return setupNote(name);
            }, 'Could not make the setup file.');
            return;
        }
        const added = stores.filter((s) => !laptop.stores.some((had) => had.name === s));
        run(async () => {
            await setBuyingLaptopStores(storeId, laptop.id, stores);
            return {
                title: 'Stores saved',
                text: added.length
                    ? `On the ${laptop.label}, open "US order bot settings" on the desktop: type the card of ${added.join(', ')} and `
                        + 'pick the browser profile it buys in.'
                    : `The ${laptop.label} buys for ${stores.join(', ')}.`,
            };
        }, 'Could not save the stores.');
    };

    if (confirm) {
        const { kind, laptop } = confirm;
        const replace = kind === 'replace';
        return (
            <ConfirmModal
                open={open}
                onClose={() => setConfirm(null)}
                onConfirm={() => (replace ? newSetup(laptop) : remove(laptop))}
                title={replace ? `New setup file for the ${laptop.label}?` : `Remove the ${laptop.label}?`}
                message={replace
                    ? `The ${laptop.label} you have now stops buying. Run the new file on the laptop you want to use. Your other laptops go on.`
                    : 'It stops buying. Orders already bought stay in the app.'}
                confirmLabel={replace ? 'Download setup' : 'Remove'}
                variant={replace ? 'primary' : 'danger'}
            />
        );
    }

    const error = actionError || loadError;
    const laptops = data?.laptops || [];
    const others = (data?.others || []).filter((o) => o.online).map((o) => o.label);
    const missing = (choose) => (data?.missing_accounts || []).filter((m) => m.choose === choose)
        .map((m) => `${m.store} (${m.vendor})`).join(', ');

    return (
        <Modal
            open={open}
            onClose={onClose}
            title={form ? (form.laptop ? `Stores of the ${form.laptop.label}` : 'Add a buying laptop') : 'US buying laptops'}
        >
            <div className="-mx-6 max-h-[70vh] space-y-4 overflow-y-auto px-6">
                {error && <p role="alert" className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
                {form && data && (
                    <StoresForm
                        laptop={form.laptop}
                        data={data}
                        busy={busy}
                        onSave={save}
                        onBack={() => { setForm(null); setActionError(''); }}
                    />
                )}
                {!form && (
                    <>
                        <p className="text-sm text-slate-600 dark:text-slate-400">
                            Each laptop buys the orders of its own stores after you click Process, or at the ordering times
                            you set, and reads the tracking of the orders it bought. Fetching stays on the fetch laptops.
                        </p>
                        {note && (
                            <div role="status" className="rounded-lg bg-accent-50 px-3 py-2 text-sm text-slate-700 dark:bg-accent-500/10 dark:text-slate-200">
                                <p className="font-medium">{note.title}</p>
                                <p className="mt-0.5">{note.text}</p>
                            </div>
                        )}
                        {!data && !error && <p className="text-sm text-slate-500 dark:text-slate-400">Loading…</p>}
                    </>
                )}
                {!form && data && (
                    <>
                        {others.length > 0 && (
                            <Warning>
                                An order bot set up by hand also takes US orders: {others.join(', ')}. Close its window, so an
                                order is only bought on the laptop of its store.
                            </Warning>
                        )}
                        {laptops.length > 0 && data.no_laptop.length > 0 && (
                            <Warning>
                                No laptop buys for {data.no_laptop.join(', ')} yet. Add a laptop, or click Change stores on
                                one.
                            </Warning>
                        )}
                        {missing(true) && (
                            <Warning>
                                Choose the purchase account of {missing(true)} in Store Settings, Auto Purchasing. You have
                                more than one, and the app does not guess: nothing is bought until you choose.
                                The setup of its laptop asks for it too.
                            </Warning>
                        )}
                        {missing(false) && (
                            <Warning>
                                No purchase account in the app for {missing(false)}. The setup of its laptop makes it, when you pick
                                where the store is signed in.
                            </Warning>
                        )}
                        {data.shared_accounts.map((a) => (
                            <Warning key={a.name}>
                                {a.name} is used on more than one laptop: {a.laptops.join(' and ')}. The shop sees one account
                                on different IPs then. Give these stores to one laptop, or choose another account.
                            </Warning>
                        ))}
                        {laptops.map((laptop) => (
                            <LaptopCard
                                key={laptop.id}
                                laptop={laptop}
                                busy={busy}
                                onStores={() => { setNote(null); setActionError(''); setForm({ laptop }); }}
                                onSetup={() => setConfirm({ kind: 'replace', laptop })}
                                onRemove={() => setConfirm({ kind: 'remove', laptop })}
                            />
                        ))}
                        <div className="flex justify-end">
                            <Button
                                variant={laptops.length ? 'secondary' : 'primary'}
                                disabled={busy}
                                onClick={() => { setNote(null); setActionError(''); setForm({ laptop: null }); }}
                            >
                                <Plus className="h-4 w-4" />
                                Add laptop
                            </Button>
                        </div>
                    </>
                )}
            </div>
        </Modal>
    );
}
