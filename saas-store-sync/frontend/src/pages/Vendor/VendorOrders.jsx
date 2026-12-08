import { useCallback, useContext, useEffect, useState } from 'react';
import { AuthContext } from '../../context/AuthContext';
import api from '../../services/api';
import PageHeader from '../../components/design/PageHeader';
import Button from '../../components/ui/Button';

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
    return <div className="space-y-6">
        <PageHeader title="Order management" description={`${user?.vendor_name || 'Vendor'} · Orders and items assigned to your vendor. Read-only.`} actions={<Button variant="secondary" onClick={load} disabled={loading}>Refresh</Button>} />
        {error && <p role="alert" className="text-sm text-rose-600">{error}</p>}
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
            <table className="table-base"><thead><tr><th>Vendor PO</th><th>Ordered date</th><th>Customer</th><th>Items</th><th>Store</th><th>Status</th><th>Tracking</th><th>Vendor order number</th></tr></thead>
                <tbody>{data.results.map(order => <tr key={order.id}>
                    <td className="font-mono text-xs">{order.vendor_po}</td>
                    <td>{new Date(order.ordered_at).toLocaleString()}</td>
                    <td>{order.customer.name || [order.customer.firstName, order.customer.lastName].filter(Boolean).join(' ') || '—'}</td>
                    <td>{order.items.map((item, index) => <div key={`${item.sku}-${index}`} className="mb-2"><p>{item.title || item.sku} × {item.quantity}</p><p className="text-xs text-slate-500">SKU: {item.sku} · Vendor ID: {item.vendor_id}</p></div>)}</td>
                    <td>{order.store.name}</td><td>{order.status}<p className="text-xs text-slate-500">{order.shipping_status}</p></td>
                    <td>{order.tracking.length ? order.tracking.map((row, index) => <p key={index}>{row.carrier} {row.number}</p>) : '—'}</td>
                    <td>{order.vendor_order_number || '—'}</td>
                </tr>)}{!data.results.length && <tr><td colSpan={8}>{loading ? 'Loading orders…' : 'No orders for your vendor yet.'}</td></tr>}</tbody>
            </table>
        </div>
        <div className="flex items-center gap-3"><Button variant="secondary" disabled={!data.previous || loading} onClick={() => setPage(p => p - 1)}>Previous</Button><span className="text-sm">Page {page}</span><Button variant="secondary" disabled={!data.next || loading} onClick={() => setPage(p => p + 1)}>Next</Button></div>
    </div>;
}
