import { useEffect, useRef, useState } from 'react';
import { CircleOff, Download, X } from 'lucide-react';
import Button from '../ui/Button';
import {
    downloadTemporaryOfsFile,
    downloadTemporaryOfsTemplate,
    getTemporaryOfs,
    uploadTemporaryOfs,
} from '../../services/catalogService';

const fileInputClass = 'block w-full rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-900 px-3 py-2 text-sm text-slate-700 dark:text-slate-200 file:mr-3 file:rounded-md file:border file:border-slate-300 dark:file:border-slate-600 file:bg-slate-100 dark:file:bg-slate-800 file:px-3 file:py-1.5 file:text-sm file:font-medium file:text-slate-700 dark:file:text-slate-200';

function formatWhen(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    return date.toLocaleString();
}

export default function TemporaryOfsModal({ open, onClose, storeId, onApplied }) {
    const [status, setStatus] = useState(null);
    const [loading, setLoading] = useState(false);
    const [uploading, setUploading] = useState(false);
    const [downloading, setDownloading] = useState('');
    const [error, setError] = useState('');
    const [result, setResult] = useState(null);
    const fileRef = useRef(null);

    useEffect(() => {
        if (!open || !storeId) return undefined;
        let cancelled = false;
        setError('');
        setResult(null);
        setLoading(true);
        getTemporaryOfs(storeId)
            .then((res) => {
                if (!cancelled) setStatus(res.data || null);
            })
            .catch((err) => {
                if (cancelled) return;
                const data = err.response?.data;
                setError(data?.error || data?.detail || err.message || 'Could not load Temporary OFS.');
                setStatus(null);
            })
            .finally(() => {
                if (!cancelled) setLoading(false);
            });
        return () => {
            cancelled = true;
        };
    }, [open, storeId]);

    // Escape closes the dialog.
    useEffect(() => {
        if (!open) return undefined;
        const onKey = (e) => { if (e.key === 'Escape') onClose?.(); };
        document.addEventListener('keydown', onKey);
        return () => document.removeEventListener('keydown', onKey);
    }, [open, onClose]);

    if (!open) return null;

    const hasFile = !!status?.has_file;
    const when = formatWhen(status?.uploaded_at);

    const download = (kind) => {
        if (!storeId) return;
        setDownloading(kind);
        setError('');
        const run = kind === 'template'
            ? downloadTemporaryOfsTemplate(storeId)
            : downloadTemporaryOfsFile(storeId, status?.filename);
        run.catch((err) => {
            setError(err.message || 'Download failed.');
        }).finally(() => setDownloading(''));
    };

    const onFile = (event) => {
        const file = event.target.files?.[0];
        if (!file || !storeId) return;
        setUploading(true);
        setError('');
        setResult(null);
        uploadTemporaryOfs(storeId, file)
            .then((res) => {
                const data = res.data || {};
                setStatus({
                    has_file: true,
                    filename: data.filename,
                    uploaded_at: data.uploaded_at,
                    sku_count: data.sku_count,
                });
                setResult(data);
                onApplied?.(data.message || 'Temporary OFS file replaced.');
            })
            .catch((err) => {
                const data = err.response?.data;
                setError(data?.error || data?.detail || err.message || 'Upload failed.');
            })
            .finally(() => {
                setUploading(false);
                if (fileRef.current) fileRef.current.value = '';
            });
    };

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
            role="dialog"
            aria-modal="true"
            aria-labelledby="temporary-ofs-title"
        >
            <div className="flex max-h-[90vh] w-full max-w-lg flex-col rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-700 dark:bg-slate-900">
                <div className="flex shrink-0 items-center justify-between border-b border-slate-200 px-5 py-4 dark:border-slate-700">
                    <div className="flex items-center gap-2">
                        <CircleOff className="h-5 w-5 text-slate-500 dark:text-slate-400" aria-hidden />
                        <div>
                            <h2 id="temporary-ofs-title" className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                                Temporary OFS
                            </h2>
                            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                                Hold SKUs at inventory 0 until a later file takes them off.
                            </p>
                        </div>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        className="rounded-md p-1 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800"
                        aria-label="Close"
                        disabled={uploading}
                    >
                        <X className="h-5 w-5" />
                    </button>
                </div>
                <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
                    <p className="text-sm text-slate-600 dark:text-slate-400">
                        The sheet has two columns, SKU and STATUS. <strong>Add</strong> keeps that
                        SKU at inventory 0, including on later inventory updates. <strong>Remove</strong>,
                        or leaving a SKU out of the new file, takes it off the list. Stock comes back
                        on the next inventory update. A new upload replaces the last file.
                    </p>

                    <div className="flex flex-wrap gap-2">
                        <Button
                            variant="secondary"
                            size="sm"
                            onClick={() => download('template')}
                            disabled={!!downloading || uploading}
                        >
                            <Download className="mr-1.5 h-4 w-4" />
                            {downloading === 'template' ? 'Downloading…' : 'Download template'}
                        </Button>
                        <Button
                            variant="secondary"
                            size="sm"
                            onClick={() => download('file')}
                            disabled={!hasFile || !!downloading || uploading || loading}
                            title={hasFile ? 'Download the file currently stored for this store' : 'Upload a file first'}
                        >
                            <Download className="mr-1.5 h-4 w-4" />
                            {downloading === 'file' ? 'Downloading…' : 'Download last file'}
                        </Button>
                    </div>

                    {loading && (
                        <p className="text-xs text-slate-500 dark:text-slate-400">Loading the current file…</p>
                    )}
                    {!loading && hasFile && (
                        <p className="text-xs text-slate-500 dark:text-slate-400">
                            Current file: <span className="font-medium text-slate-700 dark:text-slate-200">{status.filename}</span>
                            {when ? ` · ${when}` : ''}
                            {status.sku_count != null ? ` · ${status.sku_count} SKU${status.sku_count === 1 ? '' : 's'} held at 0` : ''}
                        </p>
                    )}
                    {!loading && status && !hasFile && (
                        <p className="text-xs text-slate-500 dark:text-slate-400">No file uploaded for this store yet.</p>
                    )}

                    <div className="space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3 dark:border-slate-700 dark:bg-slate-800/40">
                        <p className="text-xs font-semibold text-slate-700 dark:text-slate-300">Upload new file</p>
                        <p className="text-xs text-slate-500 dark:text-slate-400">
                            This replaces the stored file. SKUs in the new file with Add are the whole hold list.
                        </p>
                        <input
                            ref={fileRef}
                            type="file"
                            accept=".xlsx,.xlsm,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                            className={fileInputClass}
                            disabled={uploading}
                            onChange={onFile}
                        />
                    </div>

                    {error && <p className="text-sm text-rose-600 dark:text-rose-400">{error}</p>}
                    {result?.message && (
                        <div className="space-y-1 text-sm text-emerald-700 dark:text-emerald-300">
                            <p>{result.message}</p>
                            {result.unmatched_count > 0 && (
                                <p className="text-amber-700 dark:text-amber-300">
                                    Not on this store: {(result.unmatched || []).join(', ')}
                                    {result.unmatched_count > (result.unmatched || []).length
                                        ? `, and ${result.unmatched_count - result.unmatched.length} more`
                                        : ''}
                                </p>
                            )}
                        </div>
                    )}
                </div>
                <div className="flex shrink-0 justify-end gap-2 border-t border-slate-200 px-5 py-3 dark:border-slate-700">
                    <Button variant="secondary" onClick={onClose} disabled={uploading}>Close</Button>
                </div>
            </div>
        </div>
    );
}
