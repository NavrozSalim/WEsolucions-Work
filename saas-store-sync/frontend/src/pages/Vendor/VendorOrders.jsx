import { useCallback, useContext, useEffect, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { AuthContext } from '../../context/AuthContext';
import api from '../../services/api';
import PageHeader from '../../components/design/PageHeader';
import Button from '../../components/ui/Button';
import Input from '../../components/ui/Input';

function customerLabel(customer) {
    return customer?.name || [customer?.firstName, customer?.lastName].filter(Boolean).join(' ') || '—';
}

function addressLines(address) {
    if (!address) return [];
    const cityLine = [address.city, address.state, address.postcode].filter(Boolean).join(' ');
    return [address.company, address.line1, address.line2, cityLine, address.country].filter(Boolean);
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

    return (
        <>
            <tr className="border-t border-slate-100 dark:border-slate-800">
                <td className="px-3 py-2">
                    <button type="button" className="inline-flex items-center gap-1 font-mono text-xs text-sky-700 dark:text-sky-300" onClick={() => setOpen((value) => !value)} aria-expanded={open}>
                        {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                        {order.vendor_po}
                    </button>
                </td>
                <td className="px-3 py-2">{new Date(order.ordered_at).toLocaleString()}</td>
                <td className="px-3 py-2">{customerLabel(customer)}</td>
                <td className="px-3 py-2">
                    {order.items.map((item, index) => (
                        <div key={`${item.sku}-${index}`} className="mb-2">
                            <p>{item.title || item.sku} × {item.quantity}</p>
                            <p className="text-xs text-slate-500">SKU: {item.sku} · Vendor ID: {item.vendor_id}</p>
                        </div>
                    ))}
                </td>
                <td className="px-3 py-2">{order.store.name}</td>
                <td className="px-3 py-2">{order.status}<p className="text-xs text-slate-500">{order.shipping_status}</p></td>
                <td className="px-3 py-2 align-top">
                    <Input label="Tracking number" value={trackingNumber} onChange={(e) => setTrackingNumber(e.target.value)} />
                    <Input className="mt-2" label="Carrier" value={carrier} onChange={(e) => setCarrier(e.target.value)} />
                </td>
                <td className="px-3 py-2 align-top">
                    <Input label="Vendor order number" value={vendorOrderNumber} onChange={(e) => setVendorOrderNumber(e.target.value)} />
                    <Button className="mt-2" type="button" size="sm" disabled={saving} onClick={save}>
                        {saving ? 'Saving…' : 'Save IDs'}
                    </Button>
                    {error && <p className="mt-1 text-xs text-rose-600">{error}</p>}
                </td>
            </tr>
            {open && (
                <tr className="bg-slate-50 dark:bg-slate-950/40">
                    <td colSpan={8} className="px-4 py-3">
                        <div className="grid gap-4 sm:grid-cols-2">
                            <div>
                                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Customer</p>
                                <p className="mt-1 font-medium">{customerLabel(customer)}</p>
                                {customer.email && <p className="text-sm text-slate-600 dark:text-slate-300">{customer.email}</p>}
                                {customer.phone && <p className="text-sm text-slate-600 dark:text-slate-300">{customer.phone}</p>}
                                {!customer.email && !customer.phone && <p className="text-sm text-slate-500">No phone or email on this order.</p>}
                            </div>
                            <div>
                                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Shipping address</p>
                                {lines.length ? lines.map((line) => <p key={line} className="text-sm">{line}</p>) : <p className="text-sm text-slate-500">No shipping address.</p>}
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
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const load = useCallback(async () => {
        setLoading(true); setError('');
        try { setData((await api.get('/vendor-portal/orders/', { params: { page } })).data); }
        catch { setError('Could not load orders. Please retry.'); }
        finally { setLoading(false); }
    }, [page]);
    useEffect(() => { load(); }, [load]);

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
                description={`${user?.vendor_name || 'Vendor'} · Open an order for the customer and address. Type the vendor order number and tracking, then save.`}
                actions={<Button variant="secondary" onClick={load} disabled={loading}>Refresh</Button>}
            />
            {error && <p role="alert" className="text-sm text-rose-600">{error}</p>}
            <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
                <table className="table-base">
                    <thead>
                        <tr>
                            <th>Vendor PO</th><th>Ordered date</th><th>Customer</th><th>Items</th><th>Store</th><th>Status</th><th>Tracking</th><th>Vendor order number</th>
                        </tr>
                    </thead>
                    <tbody>
                        {(data.results || []).map((order) => <OrderRow key={order.id} order={order} onSaved={replaceOrder} />)}
                        {!data.results?.length && <tr><td colSpan={8}>{loading ? 'Loading orders…' : 'No orders for your vendor yet.'}</td></tr>}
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
