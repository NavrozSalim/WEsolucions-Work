import api from './api';
import { apiDownload } from '../utils/downloadFile';

export const getStores = () => api.get('/stores/');
export const createStore = (data) => api.post('/stores/', data);
export const getMarketplaces = () => api.get('/marketplaces/');
export const getVendors = () => api.get('/vendors/');
export const getStore = (id) => api.get(`/stores/${id}/`);
export const updateStore = (id, data) => api.patch(`/stores/${id}/`, data);
/** Auto Purchasing step: your purchase accounts (Chrome profiles on the laptop) for a region / vendor. */
export const getMyPurchaseAccounts = (region, vendor) =>
    api.get('/purchase-accounts/', { params: { region, vendor } }).then((r) => r.data.accounts || []);
export const updateStoreActive = (id, isActive) => api.patch(`/stores/${id}/`, { is_active: isActive });
export const deleteStore = (id) => api.delete(`/stores/${id}/`);

export const validateStore = (id) => api.post(`/stores/${id}/validate/`);

/** Test Connection — same as validate; persists connection_status on saved stores. */
export const testStoreConnection = (id) => api.post(`/stores/${id}/test-connection/`);

/** Test Walmart JSON credentials before creating a store. */
export const testWalmartConnection = (data) => api.post('/stores/test-walmart-connection/', data);

/** Test Sears JSON credentials before creating a store. */
export const testSearsConnection = (data) => api.post('/stores/test-sears-connection/', data);

/** Test Etsy JSON credentials before creating a store. */
export const testEtsyConnection = (data) => api.post('/stores/test-etsy-connection/', data);

/** Test Temu App Key / Secret / Access Token before creating a store. */
export const testTemuConnection = (data) => api.post('/stores/test-temu-connection/', data);

/** Test Shopify shop domain + Client ID/secret before creating a Shopify store (returns locations). */
export const testShopifyConnection = (data) => api.post('/stores/test-shopify-connection/', data);

/** Saved Shopify store: shop name, locations and missing app permissions. */
export const shopifyCheck = (id) => api.post(`/stores/${id}/shopify-check/`);

/** Link catalog rows to Shopify variants by SKU and preview the next price/stock push. */
export const shopifyMatch = (id, { save = true } = {}) =>
    api.post(`/stores/${id}/shopify-match/`, { save }, { timeout: 150000 });

/** Download Shopify variants as a catalog upload CSV (default: only those not in the catalog). */
export const downloadShopifyProducts = (id, { all = false } = {}) =>
    apiDownload(api, `/stores/${id}/shopify-export/`, {
        params: all ? { all: 1 } : undefined,
        fallbackFilename: 'shopify_products.csv',
        mimeType: 'text/csv',
        timeout: 150000,
    });

/** Build the AU Seller Center authorization URL for a Temu app. */
export const getTemuAuthorizeUrl = (data) => api.post('/stores/temu-authorize-url/', data);

/** Swap a Temu authorization code for a per-mall access token + mall id. */
export const exchangeTemuCode = (data) => api.post('/stores/temu-exchange-code/', data);

/** Upload / overwrite Nora Inventory Excel for a store. */
export const uploadNoraInventory = (storeId, file) => {
    const form = new FormData();
    form.append('file', file);
    return api.post(`/stores/${storeId}/nora-inventory/`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

/** Upload / overwrite Wallkoala Excel (Vendor ID, Vendor Price, Vendor Inventory). */
export const uploadWallkoalaInventory = (storeId, file, vendorId) => {
    const form = new FormData();
    form.append('file', file);
    if (vendorId) form.append('vendor_id', vendorId);
    return api.post(`/stores/${storeId}/wallkoala-inventory/`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

/** Upload / replace the V8 file (column A SKU, column B Inventory, AU Price). */
export const uploadV8Inventory = (storeId, file) => {
    const form = new FormData();
    form.append('file', file);
    return api.post(`/stores/${storeId}/v8-inventory/`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

/** Check a V8 file before the store exists. Saves nothing. */
export const checkV8Inventory = (file) => {
    const form = new FormData();
    form.append('file', file);
    return api.post('/stores/v8-inventory-check/', form, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

export const getSyncSchedule = (storeId) => api.get(`/stores/${storeId}/sync/schedule/`);
export const updateSyncSchedule = (storeId, data) => api.put(`/stores/${storeId}/sync/schedule/`, data);
export const createSyncSchedule = (storeId, data) => api.post(`/stores/${storeId}/sync/schedule/`, data);

export const triggerStoreUpdate = (storeId, runInline = true) =>
    api.post(`/stores/${storeId}/sync/update/`, { run_inline: runInline });

/** Poll Celery job until run_store_update finishes (or timeout). */
export const getStoreSyncJobStatus = (storeId, jobId) =>
    api.get(`/stores/${storeId}/sync/jobs/${jobId}/`);

export function pollStoreUpdateJob(storeId, jobId, options = {}) {
    const intervalMs = options.intervalMs ?? 1500;
    const maxWaitMs = options.maxWaitMs ?? 180000;
    const start = Date.now();

    return new Promise((resolve, reject) => {
        const poll = () => {
            getStoreSyncJobStatus(storeId, jobId)
                .then((res) => {
                    const d = res.data;
                    if (d.ready) {
                        if (d.successful) resolve(d.result);
                        else reject(new Error(d.error || 'Update task failed'));
                        return;
                    }
                    if (Date.now() - start > maxWaitMs) {
                        reject(
                            new Error(
                                'Timed out waiting for update. Start a Celery worker: celery -A core worker'
                            )
                        );
                        return;
                    }
                    setTimeout(poll, intervalMs);
                })
                .catch(reject);
        };
        poll();
    });
}

/** Human-readable summary for run_store_update task result. */
export function formatStoreUpdateResult(r) {
    if (!r || typeof r !== 'object') return { message: 'Update finished.', variant: 'info' };

    if (r.skipped && r.reason === 'not_connected') {
        return { message: 'Update skipped: store not connected.', variant: 'error' };
    }
    if (r.skipped && r.reason === 'store_not_found') {
        return { message: r.hint || 'Store not found.', variant: 'error' };
    }

    const processed = r.listings_processed;
    const scraped = r.scraped;
    const pushed = r.pushed;
    const parts = [];
    if (processed != null) parts.push(`${processed} listing(s) processed`);
    if (scraped != null) parts.push(`${scraped} scraped OK`);
    if (pushed != null) parts.push(`${pushed} pushed to marketplace`);
    if (r.push_failed) parts.push(`${r.push_failed} push failed`);
    if (r.push_skipped) parts.push(`${r.push_skipped} not pushed (missing Reverb listing ID)`);

    let message = parts.length ? parts.join(' · ') : 'Update finished.';
    if (r.hint) message += ` — ${r.hint}`;
    if (r.error_summary && r.error_summary !== r.hint && !message.includes(r.error_summary)) {
        message += ` — ${r.error_summary}`;
    }
    if (Array.isArray(r.push_errors) && r.push_errors.length) {
        const first = r.push_errors[0];
        const errHint = [first.sku, first.error].filter(Boolean).join(': ');
        if (errHint) message += ` (${errHint.slice(0, 140)}${errHint.length > 140 ? '…' : ''})`;
    }
    if (r.store_is_active === false) {
        message +=
            ' Tip: Store “Active” is off — turn it on for scheduled daily sync; manual Update still ran.';
    }

    const procN = Number(processed ?? 0);
    const scrapedN = Number(scraped ?? 0);
    const pushedN = Number(pushed ?? 0);
    const nothingDone = procN === 0 && scrapedN === 0 && pushedN === 0 && !r.push_failed;

    let variant = 'success';
    if (r.push_failed > 0) variant = 'error';
    else if (nothingDone || (procN > 0 && scrapedN === 0)) variant = 'info';
    else if (r.error_summary || r.push_skipped > 0 || r.hint) variant = 'info';

    return { message, variant };
}

export const getDashboardSummary = (params) => api.get('/analytics/dashboard/', { params });
export const getAnalyticsCharts = (params) => api.get('/analytics/charts/', { params });
export const getLiveJobs = () => api.get('/analytics/live-jobs/', { timeout: 60_000 });
