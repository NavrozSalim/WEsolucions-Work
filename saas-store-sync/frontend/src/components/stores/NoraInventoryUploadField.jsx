import { useRef, useState } from 'react';
import { UploadCloud } from 'lucide-react';
import Button from '../ui/Button';
import {
    checkV8Inventory,
    uploadNoraInventory,
    uploadV8Inventory,
    uploadWallkoalaInventory,
} from '../../services/storeService';

/** True when vendor row is Nora Inventory (by code or name). */
export function isNoraVendor(vendor) {
    if (!vendor) return false;
    if (typeof vendor === 'string') {
        const s = vendor.trim().toLowerCase();
        return s.includes('nora');
    }
    const code = String(vendor.code || '').trim().toLowerCase();
    const name = String(vendor.name || vendor.label || '').trim().toLowerCase();
    return (
        code === 'noraau'
        || code === 'nora'
        || code.includes('nora')
        || name === 'nora inventory'
        || name.includes('nora')
    );
}

/** True when vendor row is Wallkoala (by code or name). */
export function isWallkoalaVendor(vendor) {
    if (!vendor) return false;
    const s = typeof vendor === 'string'
        ? vendor
        : `${vendor.code || ''} ${vendor.name || ''} ${vendor.label || ''}`;
    return /wall\s*koala|wallkoala/i.test(s);
}

/** True when vendor row is V8 (by code or name). */
export function isV8Vendor(vendor) {
    if (!vendor) return false;
    const norm = (v) => String(v || '').trim().toLowerCase().replace(/[\s_-]/g, '');
    if (typeof vendor === 'string') return norm(vendor) === 'v8';
    return norm(vendor.code) === 'v8' || norm(vendor.name) === 'v8';
}

/** Upload kind for a vendor row, or '' when it has no file upload. */
export function inventoryFileKind(vendor) {
    if (isV8Vendor(vendor)) return 'v8';
    if (isWallkoalaVendor(vendor)) return 'wallkoala';
    if (isNoraVendor(vendor)) return 'nora';
    return '';
}

/** Upload a saved store's file for this vendor kind. */
export function uploadInventoryFile(kind, storeId, file, vendorId) {
    if (kind === 'v8') return uploadV8Inventory(storeId, file);
    if (kind === 'wallkoala') return uploadWallkoalaInventory(storeId, file, vendorId);
    return uploadNoraInventory(storeId, file);
}

/**
 * Excel upload for Nora Inventory, Wallkoala or V8 vendor settings.
 * When storeId is set, uploads immediately. Otherwise keeps the File for
 * the parent to upload after store create.
 */
export default function NoraInventoryUploadField({
    kind = 'nora',
    vendorId = null,
    storeId = null,
    fileName = '',
    uploadedAt = null,
    pendingFile = null,
    onPendingFile,
    onUploaded,
    onError,
}) {
    const inputRef = useRef(null);
    const [uploading, setUploading] = useState(false);
    const [localMsg, setLocalMsg] = useState('');
    const isWallkoala = kind === 'wallkoala';
    const isV8 = kind === 'v8';
    const label = isV8 ? 'V8' : isWallkoala ? 'Wallkoala' : 'Nora';

    const handlePick = (e) => {
        const file = e.target.files?.[0] || null;
        if (inputRef.current) inputRef.current.value = '';
        if (!file) return;

        if (!storeId && isV8) {
            // Check the file now so a rejected file is not silently dropped after the store is saved.
            setUploading(true);
            setLocalMsg('');
            checkV8Inventory(file)
                .then((res) => {
                    onPendingFile?.(file);
                    setLocalMsg(res.data?.message || `Selected: ${file.name} (uploads after you save the store)`);
                })
                .catch((err) => {
                    onPendingFile?.(null);
                    const detail = err.response?.data?.detail || 'V8 file was rejected.';
                    setLocalMsg(detail);
                    onError?.(detail);
                })
                .finally(() => setUploading(false));
            return;
        }

        if (!storeId) {
            onPendingFile?.(file);
            setLocalMsg(`Selected: ${file.name} (uploads after you save the store)`);
            return;
        }

        setUploading(true);
        setLocalMsg('');
        uploadInventoryFile(kind, storeId, file, vendorId)
            .then((res) => {
                const msg = res.data?.message || `Uploaded ${file.name}`;
                setLocalMsg(msg);
                onUploaded?.(res.data);
            })
            .catch((err) => {
                const detail = err.response?.data?.detail || `${label} upload failed.`;
                setLocalMsg(detail);
                onError?.(detail);
            })
            .finally(() => setUploading(false));
    };

    const displayName = pendingFile?.name || fileName || '';

    return (
        <div className="rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50/60 dark:bg-amber-950/20 p-3 space-y-2">
            <p className="text-sm font-medium text-slate-800 dark:text-slate-200">
                {isV8 ? 'V8 file' : isWallkoala ? 'Wallkoala Excel' : 'Nora Inventory Excel'}
            </p>
            <p className="text-xs text-slate-600 dark:text-slate-400">
                {isV8 ? (
                    <>
                        Upload the V8 product file. Column A is the <strong>SKU</strong>, column B
                        must be headed <strong>Inventory</strong>, and the sheet must have an{' '}
                        <strong>AU Price</strong> column (column H). The file is rejected if column B
                        has another heading, AU Price is missing, or a SKU appears more than once.
                        Each V8 listing&apos;s Vendor ID is matched to the SKU. Stock is the Inventory
                        value, after this store&apos;s inventory ranges. The selling price is AU Price
                        plus this store&apos;s price margins. NZ Price is not used.
                    </>
                ) : isWallkoala ? (
                    <>
                        Upload the vendor file. Columns are <strong>Vendor ID</strong>,{' '}
                        <strong>Vendor Price</strong>, <strong>Vendor Shipping Price</strong>,
                        and <strong>Vendor Inventory</strong>. Vendor Shipping Price is not
                        added to the cost. Start Scraping matches Vendor ID, then applies
                        this store&apos;s price margins and inventory ranges.
                    </>
                ) : (
                    <>
                        Upload the Australian inventory file. System reads sheet &quot;Export inventory&quot;,
                        columns BarCode + Available inventory, then cleans -G1/-G2/-G3/-V1/-V2/-V3
                        with pivot sum. Stock is applied on Start Scraping; price comes from each
                        product&apos;s Vendor URL (eBay AU).
                    </>
                )}
            </p>
            <div className="flex flex-wrap items-center gap-2">
                <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={uploading}
                    onClick={() => inputRef.current?.click()}
                >
                    <UploadCloud className="mr-1.5 h-4 w-4" />
                    {uploading ? 'Uploading…' : displayName ? 'Replace file' : 'Choose file'}
                </Button>
                <input
                    ref={inputRef}
                    type="file"
                    accept={isV8 ? '.xlsx,.xlsm,.csv' : isWallkoala ? '.xlsx,.xlsm,.xls,.csv' : '.xlsx,.xlsm,.xls'}
                    className="hidden"
                    onChange={handlePick}
                />
                {displayName && (
                    <span className="text-xs text-slate-600 dark:text-slate-400 truncate max-w-[16rem]">
                        {displayName}
                        {uploadedAt ? ` · ${new Date(uploadedAt).toLocaleString()}` : ''}
                    </span>
                )}
            </div>
            {localMsg && (
                <p className="text-xs text-slate-700 dark:text-slate-300">{localMsg}</p>
            )}
        </div>
    );
}
