import { useState } from 'react';
import Button from '../ui/Button';
import { downloadShopifyProducts, shopifyMatch } from '../../services/storeService';

const n = (v) => Number(v || 0).toLocaleString();

/**
 * Shopify store: link catalog rows to Shopify variants by SKU (nothing is sent to
 * Shopify), show what the next sync would change, and download Shopify products
 * that are not in the catalog as an upload file.
 */
export default function ShopifyProductsPanel({ storeId }) {
    const [matching, setMatching] = useState(false);
    const [downloading, setDownloading] = useState('');
    const [result, setResult] = useState(null);
    const [error, setError] = useState('');

    const runMatch = async () => {
        setMatching(true);
        setError('');
        try {
            const res = await shopifyMatch(storeId, { save: true });
            setResult(res.data || null);
        } catch (err) {
            setError(err.response?.data?.detail || err.message || 'Match failed.');
        } finally {
            setMatching(false);
        }
    };

    const runDownload = async (all) => {
        setDownloading(all ? 'all' : 'missing');
        setError('');
        try {
            await downloadShopifyProducts(storeId, { all });
        } catch (err) {
            setError(err.message || 'Download failed.');
        } finally {
            setDownloading('');
        }
    };

    return (
        <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900/40 p-4 space-y-3">
            <div>
                <p className="text-sm font-medium text-slate-800 dark:text-slate-100">Shopify products</p>
                <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                    Match products links catalog rows to Shopify by SKU and shows what the next sync would change.
                    It does not change anything in Shopify. Prices and stock are sent by Manual sync or the schedule.
                    To add Shopify products to the catalog, download them, fill Vendor Name and Vendor URL, and upload the file in Catalog.
                </p>
            </div>
            <div className="flex flex-wrap gap-2">
                <Button type="button" onClick={runMatch} disabled={matching}>
                    {matching ? 'Matching… (can take a minute)' : 'Match products'}
                </Button>
                <Button type="button" variant="secondary" onClick={() => runDownload(false)} disabled={!!downloading}>
                    {downloading === 'missing' ? 'Preparing…' : 'Download products not in catalog'}
                </Button>
                <Button type="button" variant="secondary" onClick={() => runDownload(true)} disabled={!!downloading}>
                    {downloading === 'all' ? 'Preparing…' : 'Download all products'}
                </Button>
            </div>
            {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}
            {result && (
                <div className="space-y-2 text-sm text-slate-700 dark:text-slate-300">
                    {!result.complete && (
                        <p className="text-amber-700 dark:text-amber-400">
                            The shop is large and the list was cut off after 90 seconds. Run Match again to continue linking.
                        </p>
                    )}
                    <ul className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1">
                        <li>Shopify variants: <b>{n(result.shopify_variants)}</b></li>
                        <li>Catalog rows matched: <b>{n(result.matched)}</b> ({n(result.newly_linked)} new)</li>
                        <li>Catalog rows not in Shopify: <b>{n(result.catalog_not_in_shopify)}</b></li>
                        <li>Shopify variants not in catalog: <b>{n(result.shopify_not_in_catalog)}</b></li>
                        <li>Next sync changes price on: <b>{n(result.price_changes)}</b></li>
                        <li>Next sync changes stock on: <b>{n(result.stock_changes)}</b></li>
                        {result.shopify_without_sku > 0 && (
                            <li>Shopify variants with no SKU (skipped): <b>{n(result.shopify_without_sku)}</b></li>
                        )}
                        {result.duplicate_sku_count > 0 && (
                            <li className="text-amber-700 dark:text-amber-400">
                                SKUs used twice in Shopify (not linked): <b>{n(result.duplicate_sku_count)}</b>
                            </li>
                        )}
                    </ul>
                    {result.duplicate_skus?.length > 0 && (
                        <p className="text-xs text-slate-500 dark:text-slate-400">
                            Duplicate SKUs: {result.duplicate_skus.join(', ')}
                        </p>
                    )}
                    {result.catalog_not_in_shopify_sample?.length > 0 && (
                        <p className="text-xs text-slate-500 dark:text-slate-400">
                            Not found in Shopify (first {result.catalog_not_in_shopify_sample.length}): {result.catalog_not_in_shopify_sample.join(', ')}
                        </p>
                    )}
                    {result.changes_sample?.length > 0 && (
                        <div className="overflow-x-auto">
                            <table className="min-w-full text-xs">
                                <thead>
                                    <tr className="text-left text-slate-500 dark:text-slate-400">
                                        <th className="py-1 pr-3 font-medium">SKU</th>
                                        <th className="py-1 pr-3 font-medium">Title</th>
                                        <th className="py-1 pr-3 font-medium">Price now → next sync</th>
                                        <th className="py-1 pr-3 font-medium">Stock now → next sync</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {result.changes_sample.map((c) => (
                                        <tr key={`${c.sku}-${c.title}`} className="border-t border-slate-100 dark:border-slate-800">
                                            <td className="py-1 pr-3 font-mono">{c.sku}</td>
                                            <td className="py-1 pr-3 max-w-[16rem] truncate" title={c.title}>{c.title}</td>
                                            <td className="py-1 pr-3">
                                                {c.price_change ? `${c.price_from ?? '—'} → ${c.price_to}` : (c.price_from ?? '—')}
                                            </td>
                                            <td className="py-1 pr-3">
                                                {c.stock_change
                                                    ? `${c.stock_from ?? 'not stocked here'} → ${c.stock_to}`
                                                    : (c.stock_from ?? '—')}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                                First {result.changes_sample.length} changes shown.
                            </p>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
