import { useCallback, useContext, useEffect, useState } from 'react';
import { AuthContext } from '../../context/AuthContext';
import api from '../../services/api';
import PageHeader from '../../components/design/PageHeader';
import Button from '../../components/ui/Button';

export default function VendorInventory() {
    const { user } = useContext(AuthContext);
    const [file, setFile] = useState(null);
    const [data, setData] = useState({ results: [] });
    const [page, setPage] = useState(1);
    const [loading, setLoading] = useState(true);
    const [busy, setBusy] = useState(false);
    const [exporting, setExporting] = useState(null);
    const [error, setError] = useState('');
    const [message, setMessage] = useState('');
    const load = useCallback(async () => {
        setLoading(true);
        try { setData((await api.get('/vendor-portal/inventory/', { params: { page } })).data); }
        catch { setError('Could not load upload history. Please retry.'); }
        finally { setLoading(false); }
    }, [page]);
    useEffect(() => { load(); }, [load]);

    async function upload(event) {
        event.preventDefault();
        if (busy) return;
        if (!file) {
            setError('Choose a file, then upload it.');
            document.getElementById('inventory-file')?.click();
            return;
        }
        setBusy(true); setError(''); setMessage('');
        const body = new FormData(); body.append('file', file);
        try {
            const { data: result } = await api.post('/vendor-portal/inventory/', body);
            setMessage(`Uploaded ${result.row_count} rows to ${result.store_count} stores.`);
            setFile(null); event.target.reset();
        } catch (err) { setError(err.response?.data?.detail || 'Upload failed. Please retry.'); }
        finally { setBusy(false); if (page !== 1) setPage(1); else await load(); }
    }

    async function download(row) {
        setExporting(row.id); setError('');
        try {
            const response = await api.get(`/vendor-portal/inventory/${row.id}/export/`, { responseType: 'blob' });
            const url = URL.createObjectURL(response.data);
            const anchor = document.createElement('a'); anchor.href = url; anchor.download = row.file_name;
            document.body.appendChild(anchor); anchor.click(); anchor.remove();
            window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        } catch { setError('Could not export this file. Please retry.'); }
        finally { setExporting(null); }
    }

    return <div className="space-y-6">
        <PageHeader title="Inventory management" description={`${user?.vendor_name || 'Vendor'} · Upload inventory for all stores in your organization.`} />
        <form onSubmit={upload} className="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-700 dark:bg-slate-900 space-y-3">
            <p className="text-sm font-medium">Inventory file</p>
            <div className="flex flex-wrap items-center gap-3">
                <input id="inventory-file" type="file" disabled={busy} onChange={(e) => { setFile(e.target.files?.[0] || null); setError(''); }} className="sr-only" />
                <Button type="button" variant="secondary" disabled={busy} onClick={() => document.getElementById('inventory-file')?.click()}>
                    Choose file
                </Button>
                <span className="text-sm text-slate-600 dark:text-slate-300">{file ? file.name : 'No file chosen'}</span>
            </div>
            <p className="text-sm text-slate-500">Files are checked using your vendor’s format before applying. Rejected files remain in the history for export.</p>
            <Button type="submit" disabled={busy}>{busy ? 'Checking and uploading…' : 'Upload inventory'}</Button>
        </form>
        {error && <p role="alert" className="text-sm text-rose-600">{error}</p>}
        {message && <p role="status" className="text-sm text-emerald-600">{message}</p>}
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
            <table className="table-base"><thead><tr><th>File name</th><th>Uploaded</th><th>Uploaded by</th><th>Rows</th><th>Status</th><th>Export</th></tr></thead>
                <tbody>{data.results.map(row => <tr key={row.id}>
                    <td>{row.file_name}</td><td>{new Date(row.created_at).toLocaleString()}</td><td>{row.uploader_name}</td><td>{row.row_count}</td>
                    <td><span className={row.status === 'failed' ? 'text-rose-600' : ''}>{row.status}</span>{row.error && <p className="max-w-md text-xs text-rose-600">{row.error}</p>}</td>
                    <td><button className="text-sky-600 hover:underline" disabled={exporting === row.id} onClick={() => download(row)}>{exporting === row.id ? 'Exporting…' : 'Export'}</button></td>
                </tr>)}{!data.results.length && <tr><td colSpan={6}>{loading ? 'Loading history…' : 'No inventory uploads yet.'}</td></tr>}</tbody>
            </table>
        </div>
        <div className="flex items-center gap-3"><Button variant="secondary" disabled={!data.previous || loading} onClick={() => setPage(p => p - 1)}>Previous</Button><span className="text-sm">Page {page}</span><Button variant="secondary" disabled={!data.next || loading} onClick={() => setPage(p => p + 1)}>Next</Button><Button variant="secondary" onClick={load} disabled={loading}>Refresh</Button></div>
    </div>;
}
