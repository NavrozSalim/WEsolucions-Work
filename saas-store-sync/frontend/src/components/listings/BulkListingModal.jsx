import { useRef, useState } from 'react';
import { Download, UploadCloud, X } from 'lucide-react';
import Button from '../ui/Button';
import Select from '../ui/Select';
import { bulkUploadListings, downloadListingTemplate } from '../../services/listingService';
import { BunningsCategoryMultiSelect } from './BunningsCatalogSelects';
import FileDropzone from '../ui/FileDropzone';

const ACTION_OPTIONS = [
    { value: 'create', label: 'Create — new listings' },
    { value: 'update', label: 'Update — fix created products' },
    { value: 'mapped', label: 'Mapped — already on the store' },
    { value: 'delete_system', label: 'Delete from the system' },
    { value: 'delete', label: 'Delete from the marketplace' },
];

const MYDEAL_DELETE_SCOPE_OPTIONS = [
    { value: 'mapped', label: 'Mapped products' },
    { value: 'unmapped', label: 'Not mapped (on MyDeal only)' },
];

/** Bulk listing upload: one action per file (Create, Mapped, or Delete). */
export default function BulkListingModal({ open, onClose, onImported, storeId, marketplaceCode = '' }) {
    const code = String(marketplaceCode || '').trim().toLowerCase();
    const isReverb = code === 'reverb';
    const isMydeal = code === 'mydeal';
    const isEtsy = code === 'etsy';
    const isBunnings = code === 'bunnings';
    const isTemu = code === 'temu';
    const isShopify = code === 'shopify';
    const templateLabel = isReverb
        ? 'Reverb'
        : isMydeal
            ? 'MyDeal'
            : isEtsy
                ? 'Etsy'
                : isBunnings
                    ? 'Bunnings'
                    : isTemu
                        ? 'Temu'
                        : isShopify
                            ? 'Shopify'
                            : 'marketplace';
    const fileRef = useRef(null);
    const [file, setFile] = useState(null);
    const [action, setAction] = useState('create');
    const [uploading, setUploading] = useState(false);
    const [downloading, setDownloading] = useState(false);
    const [error, setError] = useState('');
    const [result, setResult] = useState(null);
    const [bunningsCategories, setBunningsCategories] = useState([]);
    const [deleteScope, setDeleteScope] = useState('mapped');

    if (!open) return null;

    const showDeleteScope = isMydeal && action === 'delete';
    const unmappedDelete = showDeleteScope && deleteScope === 'unmapped';

    const reset = () => {
        setFile(null);
        setAction('create');
        setDeleteScope('mapped');
        setError('');
        setResult(null);
        setBunningsCategories([]);
        if (fileRef.current) fileRef.current.value = '';
    };

    const handleClose = () => {
        reset();
        onClose();
    };

    const handleTemplate = () => {
        const extra = {};
        if (isBunnings && (action === 'create' || action === 'mapped')) {
            if (!bunningsCategories.length) {
                setError('Select at least one Bunnings category, then download the template.');
                return;
            }
            extra.hierarchies = bunningsCategories.map((c) => c.code).join(',');
        }
        if (unmappedDelete) extra.scope = 'unmapped';
        setError('');
        setDownloading(true);
        const suffix = extra.hierarchies
            ? `_${bunningsCategories.length}`
            : (unmappedDelete ? '_mydeal_unmapped' : '');
        const ext = isBunnings && (action === 'create' || action === 'mapped' || action === 'update') ? 'xlsx' : 'csv';
        downloadListingTemplate(storeId, action, extra, `listing_template_${action}${suffix}.${ext}`)
            .catch((err) => setError(err.message || 'Could not download the template.'))
            .finally(() => setDownloading(false));
    };

    const handleUpload = () => {
        if (!file) {
            setError('Choose a CSV or XLSX file first.');
            return;
        }
        setUploading(true);
        setError('');
        setResult(null);
        bulkUploadListings(storeId, file, action, showDeleteScope ? deleteScope : '')
            .then((res) => {
                const data = res.data || {};
                onImported?.(data);
                if (data.async || res.status === 202 || data.status === 'pending') {
                    reset();
                    onClose();
                    return;
                }
                const failed = (data.rows || []).filter((r) => !r.valid);
                const imported = Number(data.imported) || 0;
                if (imported > 0 && failed.length === 0) {
                    reset();
                    onClose();
                    return;
                }
                setResult(data);
            })
            .catch((err) => {
                setError(err.response?.data?.detail || 'Upload failed.');
            })
            .finally(() => setUploading(false));
    };

    const invalidRows = (result?.rows || []).filter((r) => !r.valid);
    const actionHelp = {
        create: 'Each row creates a new listing. A SKU already in Created products is rejected — use Update to correct it.',
        update: 'Corrects products already in Created products. They stay as Create, so Publish sends them again. Products already live on the marketplace are left unchanged.',
        mapped: 'For products already live on the marketplace. Links them into this app by SKU. Also updates existing app rows.',
        delete_system: 'Each row needs SKU. Removes the listing from this app only. Does not call the marketplace.',
        delete: 'Each row needs SKU. Ends the listing on the marketplace in one request, then removes it from this app.',
    };

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={handleClose} aria-hidden="true" />
            <div
                className="relative flex max-h-[85vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl"
                onClick={(e) => e.stopPropagation()}
            >
                <div className="flex shrink-0 items-center justify-between border-b border-slate-200 dark:border-slate-700 px-6 py-3">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">Bulk listing upload</h2>
                    <button type="button" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={handleClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>

                <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
                    {isBunnings ? (
                        <p className="text-sm text-slate-600 dark:text-slate-400">
                            Pick leaf categories, download the Excel template, fill rows, then upload.
                            Keep row 1 (labels) and row 2 (codes). Use the same VARIANT_GROUP_CODE for size/colour variants.
                        </p>
                    ) : (
                    <p className="text-sm text-slate-600 dark:text-slate-400">
                        Choose one action for the whole file, download the matching{' '}
                        {templateLabel} template, fill rows, then upload.
                        A valid file is accepted immediately — Upload history shows{' '}
                        <strong>Pending</strong> while the server processes Create, Mapped, or Delete.
                        If rows fail, download the Excel error file from that history row.
                        Rows with errors also appear under the <strong>Errors</strong> filter on Created products.
                        Headers marked <strong>(Optional)</strong> can be left blank.
                        Optional columns <strong>Vendor Name</strong>, <strong>Marketplace Name</strong>, and{' '}
                        <strong>Store Name</strong> must match a source vendor and your store (or route to another of your stores).
                        {!isReverb && !isEtsy && (
                            <>
                                {' '}For colour/size variants use the same <strong>Parent SKU</strong> on every row
                                and a unique <strong>Child SKU</strong> per size/colour. Parent SKU and Child SKU may be
                                the same when there is no variation. Options can be left blank.
                                {isMydeal ? (
                                    <> Same Parent SKU is sent as one MyDeal product with multiple buyables.</>
                                ) : isTemu ? (
                                    <> Same Parent SKU is sent as one Temu product with multiple SKUs.</>
                                ) : isShopify ? (
                                    <> Same Parent SKU becomes one Shopify product with these as variants (up to 3 options).</>
                                ) : (
                                    <> Fill <strong>Option 1–4 Name/Value</strong> (e.g. Size / XL), and a <strong>Variation Img URL</strong> on every variant row.</>
                                )}
                            </>
                        )}
                        {isReverb && (
                            <> Reverb columns include Make, Model, Condition, Category, Vendor URL, Price, Photo URLs, status, and free_shipping.</>
                        )}
                        {isMydeal && (
                            <> MyDeal columns include Parent SKU, Category ID, Price, GTIN, shipping, delivery times, and option Name/Value pairs.</>
                        )}
                        {isShopify && (
                            <> Sale Price is the Shopify price; a higher Original Price shows as the compare-at price. Tags are comma separated; status is draft or live (Active). A SKU already on Shopify is linked and only gets price and stock.</>
                        )}
                        {isTemu && (
                            <> Temu columns include Parent SKU, Category (leaf catId), Warehouse ID, Price, Image URLs, and option Name/Value pairs.</>
                        )}
                    </p>
                    )}

                    <div className="mt-4">
                        <Select
                            label="Action for this file"
                            value={action}
                            onChange={(e) => {
                                setAction(e.target.value);
                                setDeleteScope('mapped');
                                setFile(null);
                                setBunningsCategories([]);
                                if (fileRef.current) fileRef.current.value = '';
                            }}
                            options={ACTION_OPTIONS}
                        />
                        <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                            {showDeleteScope
                                ? (unmappedDelete
                                    ? 'Products on MyDeal that are not mapped in this app. Download template lists their SKUs. Uploading sets stock to 0 and Discontinued TRUE, and sets them NotLive on MyDeal when the store uses the API.'
                                    : `${actionHelp.delete} Only SKUs mapped in this app.`)
                                : actionHelp[action]}
                        </p>
                    </div>

                    {showDeleteScope && (
                        <div className="mt-4">
                            <Select
                                label="Products to delete"
                                value={deleteScope}
                                onChange={(e) => {
                                    setDeleteScope(e.target.value);
                                    setFile(null);
                                    setResult(null);
                                    setError('');
                                    if (fileRef.current) fileRef.current.value = '';
                                }}
                                options={MYDEAL_DELETE_SCOPE_OPTIONS}
                            />
                        </div>
                    )}

                    {isBunnings && (action === 'create' || action === 'mapped') && (
                        <div className="mt-4">
                            <BunningsCategoryMultiSelect
                                storeId={storeId}
                                values={bunningsCategories}
                                onChange={setBunningsCategories}
                                required
                            />
                        </div>
                    )}

                    {error && (
                        <div className="mt-4 rounded-lg border border-rose-200 dark:border-rose-800 bg-rose-50 dark:bg-rose-900/20 px-4 py-3 text-sm text-rose-700 dark:text-rose-300">
                            {error}
                        </div>
                    )}

                    {result && (
                        <div className="mt-4 space-y-3">
                            <div className="rounded-lg border border-emerald-200 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-900/20 px-4 py-3 text-sm text-emerald-700 dark:text-emerald-300">
                                Processed {result.imported} of {result.total_rows} row(s) ({result.action || action}).
                                {invalidRows.length > 0 && ` ${invalidRows.length} row(s) had errors.`}
                            </div>
                            {invalidRows.length > 0 && (
                                <div className="max-h-40 overflow-auto rounded-lg border border-slate-200 dark:border-slate-700">
                                    <table className="w-full text-left text-xs">
                                        <thead className="bg-slate-50 dark:bg-slate-800 text-slate-500 dark:text-slate-400">
                                            <tr>
                                                <th className="px-3 py-2">Row</th>
                                                <th className="px-3 py-2">Variant</th>
                                                <th className="px-3 py-2">Errors</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            {invalidRows.map((r) => (
                                                <tr key={r.row_number} className="border-t border-slate-100 dark:border-slate-800">
                                                    <td className="px-3 py-2 text-slate-600 dark:text-slate-400">{r.row_number}</td>
                                                    <td className="px-3 py-2 text-slate-800 dark:text-slate-200">{r.variant_key || r.sku || '—'}</td>
                                                    <td className="px-3 py-2 text-rose-600 dark:text-rose-400">{(r.errors || []).join(' ')}</td>
                                                </tr>
                                            ))}
                                        </tbody>
                                    </table>
                                </div>
                            )}
                        </div>
                    )}
                </div>

                <div className="flex shrink-0 flex-col gap-3 border-t border-slate-200 dark:border-slate-700 px-6 py-4 sm:flex-row sm:flex-wrap sm:items-center">
                    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                        <Button
                            variant="secondary"
                            size="sm"
                            onClick={handleTemplate}
                            disabled={downloading || (isBunnings && (action === 'create' || action === 'mapped') && bunningsCategories.length === 0)}
                        >
                            <Download className="mr-1.5 h-4 w-4" />
                            {downloading
                                ? 'Preparing file…'
                                : (action === 'update' ? 'Download products to update' : 'Download template')}
                        </Button>
                        <FileDropzone
                            ref={fileRef}
                            accept=".csv,.xlsx"
                            onChange={(e) => setFile(e.target.files?.[0] || null)}
                            fileName={file?.name ?? null}
                            className="min-w-0 flex-1 basis-72"
                        />
                    </div>
                    <div className="flex shrink-0 items-center justify-end gap-2">
                        <Button variant="secondary" onClick={handleClose} disabled={uploading}>
                            Close
                        </Button>
                        <Button variant="primary" onClick={handleUpload} disabled={uploading || !file}>
                            <UploadCloud className="mr-1.5 h-4 w-4" />
                            {uploading ? 'Uploading…' : 'Upload & import'}
                        </Button>
                    </div>
                </div>
            </div>
        </div>
    );
}
