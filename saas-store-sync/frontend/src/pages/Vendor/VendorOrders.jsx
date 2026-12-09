import { useCallback, useContext, useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { AuthContext } from '../../context/AuthContext';
import api from '../../services/api';
import PageHeader from '../../components/design/PageHeader';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';
import Select from '../../components/ui/Select';

const EMPTY_FILTERS = {
    q: '',
    status: 'all',
    shipping: 'all',
    store: 'all',
    fulfilment: 'all',
    date_from: '',
    date_to: '',
};

function customerLabel(customer) {
    return customer?.name || [customer?.firstName, customer?.lastName].filter(Boolean).join(' ') || '—';
}

function addressLines(address) {
    if (!address) return [];
    const cityLine = [address.city, address.state, address.postcode].filter(Boolean).join(' ');
    return [address.company, address.line1, address.line2, cityLine, address.country].filter(Boolean);
}

function VendorFilters({ search, onSearch, filters, choices, onChange, onClear }) {
    const stores = choices?.stores || [];
    const statuses = choices?.statuses || [];
    const shipping = choices?.shipping || [];
    const filtering = search || Object.entries(filters).some(([key, value]) => key !== 'q' && value && value !== 'all');
    return (
        <div className="grid gap-3 rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-700 dark:bg-slate-900 sm:grid-cols-2 lg:grid-cols-4">
            <Input className="sm:col-span-2" label="Search" type="search" value={search} onChange={(e) => onSearch(e.target.value)} placeholder="Customer, PO, SKU, store, order number, or tracking" />
            <Select label="Store" value={filters.store} onChange={(e) => onChange('store', e.target.value)} options={[{ value: 'all', label: 'All stores' }, ...stores.map((store) => ({ value: store.id, label: store.name }))]} />
            <Select label="Status" value={filters.status} onChange={(e) => onChange('status', e.target.value)} options={[{ value: 'all', label: 'All statuses' }, ...statuses]} />
            <Select label="Shipping" value={filters.shipping} onChange={(e) => onChange('shipping', e.target.value)} options={[{ value: 'all', label: 'All shipping' }, ...shipping]} />
            <Select
                label="Order number / tracking"
                value={filters.fulfilment}
                onChange={(e) => onChange('fulfilment', e.target.value)}
                options={[
                    { value: 'all', label: 'All orders' },
                    { value: 'needs_ids', label: 'Missing order number and tracking' },
                    { value: 'missing_tracking', label: 'Missing tracking' },
                    { value: 'has_tracking', label: 'Has tracking' },
                    { value: 'has_order_number', label: 'Has order number' },
                ]}
            />
            <Input label="Ordered from" type="date" value={filters.date_from} onChange={(e) => onChange('date_from', e.target.value)} />
            <Input label="Ordered to" type="date" value={filters.date_to} onChange={(e) => onChange('date_to', e.target.value)} />
            {filtering && <div className="flex items-end"><Button type="button" variant="secondary" onClick={onClear}>Clear filters</Button></div>}
        </div>
    );
}

function statusLabel(value) {
    return String(value || '').replace(/_/g, ' ');
}

function OrderRow({ order, onSaved }) {
    const [open, setOpen] = useState(false);
    const [vendorOrderNumber, setVendorOrderNumber] = useState(order.vendor_order_number || '');
    const [trackingNumber, setTrackingNumber] = useState(order.tracking[0]?.number || '');
    const [carrier, setCarrier] = useState(order.tracking[0]?.carrier || '');
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState('');
    const customer = order.customer || {};
    const lines = addressLines(customer.shippingAddress);

    async function save(event) {
        event.preventDefault();
        setSaving(true);
        setError('');
        try {
            const { data } = await api.patch(`/vendor-portal/orders/${order.id}/`, {
                vendor_order_number: vendorOrderNumber,
                tracking_number: trackingNumber,
                carrier,
            });
            onSaved(data);
        } catch (err) {
            setError(err.response?.data?.detail || 'Could not save these IDs.');
        } finally {
            setSaving(false);
        }
    }

    const date = new Date(order.ordered_at);
    const savedTracking = order.tracking[0];
    const toggle = () => setOpen((value) => !value);

    return (
        <>
            <tr className="cursor-pointer" onClick={toggle}>
                <td className="whitespace-nowrap">
                    <button
                        type="button"
                        className="inline-flex items-center gap-1.5 font-mono text-xs font-medium text-sky-700 dark:text-sky-300"
                        onClick={(e) => { e.stopPropagation(); toggle(); }}
                        aria-expanded={open}
                        aria-label={`${open ? 'Hide' : 'Show'} details for ${order.vendor_po}`}
                    >
                        {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                        {order.vendor_po}
                    </button>
                </td>
                <td className="whitespace-nowrap">
                    <p>{date.toLocaleDateString()}</p>
                    <p className="text-xs text-slate-500">{date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</p>
                </td>
                <td className="whitespace-nowrap">
                    <p>{customerLabel(customer)}</p>
                    <p className="text-xs text-slate-500">{order.store.name}</p>
                </td>
                <td className="min-w-[14rem]">
                    {order.items.map((item, index) => (
                        <div key={`${item.sku}-${index}`} className={index ? 'mt-2' : ''}>
                            <p className="line-clamp-2">
                                {item.title || item.sku}
                                <span className="ml-1 font-medium text-slate-500">× {item.quantity}</span>
                            </p>
                            <p className="text-xs text-slate-500">SKU {item.sku} · Vendor ID {item.vendor_id || '—'}</p>
                        </div>
                    ))}
                </td>
                <td className="whitespace-nowrap">
                    <span className="inline-flex rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium capitalize text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                        {statusLabel(order.status)}
                    </span>
                    {order.shipping_status && <p className="mt-1 text-xs capitalize text-slate-500">{statusLabel(order.shipping_status)}</p>}
                </td>
                <td className="whitespace-nowrap text-xs">
                    {order.vendor_order_number || savedTracking ? (
                        <>
                            {order.vendor_order_number && <p><span className="text-slate-500">Order </span><span className="font-mono">{order.vendor_order_number}</span></p>}
                            {savedTracking && (
                                <p>
                                    <span className="text-slate-500">Tracking </span><span className="font-mono">{savedTracking.number}</span>
                                    {savedTracking.carrier && <span className="text-slate-500"> · {savedTracking.carrier}</span>}
                                </p>
                            )}
                        </>
                    ) : <span className="text-slate-400">Not added yet</span>}
                </td>
            </tr>
            {open && (
                <tr className="bg-slate-50 hover:bg-slate-50 dark:bg-slate-950/40 dark:hover:bg-slate-950/40">
                    <td colSpan={6} className="!p-0">
                        {/* Pinned to the visible width so the panel never scrolls off with a wide table. */}
                        <div className="@container sticky left-0 px-4 py-4" style={{ width: 'var(--vendor-orders-width, 100%)' }}>
                        <div className="grid gap-6 @2xl:grid-cols-2 @5xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1.6fr)]">
                            <div>
                                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Customer</p>
                                <p className="mt-1 font-medium">{customerLabel(customer)}</p>
                                {customer.email && <p className="text-sm text-slate-600 dark:text-slate-300">{customer.email}</p>}
                                {customer.phone && <p className="text-sm text-slate-600 dark:text-slate-300">{customer.phone}</p>}
                                {!customer.email && !customer.phone && <p className="text-sm text-slate-500">No phone or email on this order.</p>}
                            </div>
                            <div>
                                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Shipping address</p>
                                <div className="mt-1">
                                    {lines.length ? lines.map((line) => <p key={line} className="text-sm">{line}</p>) : <p className="text-sm text-slate-500">No shipping address.</p>}
                                </div>
                            </div>
                            <form onSubmit={save} className="@2xl:col-span-2 @5xl:col-span-1">
                                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Fulfilment</p>
                                <div className="mt-2 grid gap-3 @xl:grid-cols-3">
                                    <Input label="Vendor order number" value={vendorOrderNumber} onChange={(e) => setVendorOrderNumber(e.target.value)} />
                                    <Input label="Tracking number" value={trackingNumber} onChange={(e) => setTrackingNumber(e.target.value)} />
                                    <Input label="Carrier" value={carrier} placeholder="e.g. AusPost" onChange={(e) => setCarrier(e.target.value)} />
                                </div>
                                <div className="mt-3 flex items-center gap-3">
                                    <Button type="submit" size="sm" disabled={saving}>{saving ? 'Saving…' : 'Save IDs'}</Button>
                                    {error && <p className="text-xs text-rose-600">{error}</p>}
                                </div>
                            </form>
                        </div>
                        </div>
                    </td>
                </tr>
            )}
        </>
    );
}

export default function VendorOrders() {
    const { user } = useContext(AuthContext);
    const [data, setData] = useState({ results: [] });
    const [page, setPage] = useState(1);
    const [filters, setFilters] = useState(EMPTY_FILTERS);
    const [search, setSearch] = useState('');
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const load = useCallback(async () => {
        setLoading(true); setError('');
        const params = { page };
        Object.entries(filters).forEach(([key, value]) => {
            if (value && value !== 'all') params[key] = value;
        });
        try { setData((await api.get('/vendor-portal/orders/', { params })).data); }
        catch { setError('Could not load orders. Please retry.'); }
        finally { setLoading(false); }
    }, [page, filters]);
    useEffect(() => { load(); }, [load]);
    useEffect(() => {
        const timer = window.setTimeout(() => {
            setFilters((current) => (current.q === search ? current : { ...current, q: search }));
            setPage(1);
        }, 300);
        return () => window.clearTimeout(timer);
    }, [search]);
    const scroller = useRef(null);
    useEffect(() => {
        const el = scroller.current;
        if (!el || typeof ResizeObserver === 'undefined') return undefined;
        const observer = new ResizeObserver(() => el.style.setProperty('--vendor-orders-width', `${el.clientWidth}px`));
        observer.observe(el);
        return () => observer.disconnect();
    }, []);

    function replaceOrder(saved) {
        setData((current) => ({
            ...current,
            results: (current.results || []).map((order) => (order.id === saved.id ? saved : order)),
        }));
    }

    return (
        <div className="space-y-6">
            <PageHeader
                title="Order management"
                description={`${user?.vendor_name || 'Vendor'} · Click an order to see the customer and address, and to save your order number and tracking.`}
                actions={<Button variant="secondary" onClick={load} disabled={loading}>Refresh</Button>}
            />
            {error && <p role="alert" className="text-sm text-rose-600">{error}</p>}
            <VendorFilters
                search={search}
                onSearch={setSearch}
                filters={filters}
                choices={data.filter_choices}
                onChange={(key, value) => {
                    setFilters((current) => ({ ...current, [key]: value }));
                    setPage(1);
                }}
                onClear={() => {
                    setSearch('');
                    setFilters(EMPTY_FILTERS);
                    setPage(1);
                }}
            />
            {typeof data.count === 'number' && (
                <p className="text-sm text-slate-500">{data.count} order{data.count === 1 ? '' : 's'}</p>
            )}
            <div ref={scroller} className="overflow-x-auto rounded-lg border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
                <table className="table-base">
                    <thead>
                        <tr className="[&>th]:whitespace-nowrap">
                            <th>Vendor PO</th><th>Ordered</th><th>Customer / store</th><th>Items</th><th>Status</th><th>Order no. / tracking</th>
                        </tr>
                    </thead>
                    <tbody>
                        {(data.results || []).map((order) => <OrderRow key={order.id} order={order} onSaved={replaceOrder} />)}
                        {!data.results?.length && <tr><td colSpan={6} className="py-8 text-center text-slate-500">{loading ? 'Loading orders…' : 'No orders match these filters.'}</td></tr>}
                    </tbody>
                </table>
            </div>
            <div className="flex items-center gap-3">
                <Button variant="secondary" disabled={!data.previous || loading} onClick={() => setPage((p) => p - 1)}>Previous</Button>
                <span className="text-sm">Page {page}</span>
                <Button variant="secondary" disabled={!data.next || loading} onClick={() => setPage((p) => p + 1)}>Next</Button>
            </div>
        </div>
    );
}
