import { useRef, useState } from 'react';
import { UploadCloud } from 'lucide-react';
import { FileDropTarget } from '../ui/FileDropzone';
import { uploadInventoryFile } from '../stores/NoraInventoryUploadField';

const ACCEPT = {
    v8: '.xlsx,.xlsm,.csv',
    wallkoala: '.xlsx,.xlsm,.xls,.csv',
    nora: '.xlsx,.xlsm,.xls',
};

/**
 * Upload or replace a file vendor's stock file (Nora, V8, Wallkoala) from the
 * Catalog vendor card. Same upload and checks as Store Settings. Stock updates
 * from the new file on the next scrape or scheduled run.
 */
export default function VendorFileButton({ kind, label, storeId, vendorId, hasFile, onUploaded }) {
    const inputRef = useRef(null);
    const [uploading, setUploading] = useState(false);
    const [msg, setMsg] = useState('');
    const [failed, setFailed] = useState(false);

    const handlePick = (e) => {
        const file = e.target.files?.[0] || null;
        if (inputRef.current) inputRef.current.value = '';
        if (!file) return;
        setUploading(true);
        setMsg('');
        setFailed(false);
        uploadInventoryFile(kind, storeId, file, vendorId)
            .then((res) => {
                setMsg(`${res.data?.message || `Uploaded ${file.name}`} Stock updates on the next scrape.`);
                onUploaded?.(res.data);
            })
            .catch((err) => {
                setFailed(true);
                setMsg(err.response?.data?.detail || `${label} upload failed.`);
            })
            .finally(() => setUploading(false));
    };

    return (
        <div className="flex flex-col items-start gap-1 sm:items-end sm:max-w-md">
            <FileDropTarget inputRef={inputRef} accept={ACCEPT[kind] || '.xlsx,.csv'} disabled={uploading}>
            <button
                type="button"
                onClick={() => inputRef.current?.click()}
                disabled={uploading}
                className="inline-flex items-center rounded-md border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-60 dark:border-slate-600 dark:text-slate-200 dark:hover:bg-slate-800"
            >
                <UploadCloud className="mr-1.5 h-4 w-4" aria-hidden />
                {uploading ? 'Uploading…' : hasFile ? 'Replace file' : 'Upload file'}
            </button>
            </FileDropTarget>
            <input
                ref={inputRef}
                type="file"
                accept={ACCEPT[kind] || '.xlsx,.csv'}
                className="hidden"
                onChange={handlePick}
            />
            {msg && (
                <p className={`text-xs sm:text-right ${failed ? 'text-rose-600 dark:text-rose-300' : 'text-emerald-600 dark:text-emerald-300'}`}>
                    {msg}
                </p>
            )}
        </div>
    );
}
