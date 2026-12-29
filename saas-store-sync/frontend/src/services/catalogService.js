import api from './api';
import { apiDownload } from '../utils/downloadFile';

export const getCatalogStores = (marketplaceId) =>
    api.get(marketplaceId ? `/catalog/stores/?marketplace_id=${marketplaceId}` : '/catalog/stores/');

/** Fetch a single page of product mappings.
 *
 * Server pagination lives on the ProductMappingViewSet; we deliberately
 * surface one page at a time so the catalog UI renders immediately even
 * on stores with tens of thousands of rows. Search (``q``) and sync
 * status (``status``) are pushed down to SQL, not filtered client-side.
 *
 * Returns ``{ data, count, page, pageSize, totalPages, next, previous }``.
 */
export const getProducts = async (storeId, options = {}) => {
    const page = Math.max(1, options.page || 1);
    const pageSize = Math.max(1, Math.min(500, options.pageSize || 50));
    const params = { page, page_size: pageSize };
    const q = (options.q || '').trim();
    if (q) params.q = q;
    const status = (options.status || '').trim();
    if (status) params.sync_status = status;
    const config = { params };
    if (options.signal) config.signal = options.signal;

    const res = await api.get(`/stores/${storeId}/products/`, config);
    const d = res.data;
    const results = Array.isArray(d?.results) ? d.results : Array.isArray(d) ? d : [];
    const count = Number.isFinite(d?.count) ? d.count : results.length;
    return {
        data: results,
        count,
        page,
        pageSize,
        totalPages: Math.max(1, Math.ceil(count / pageSize)),
        next: d?.next || null,
        previous: d?.previous || null,
    };
};

export const getCatalogActivityLogs = (storeId) =>
    api.get(`/stores/${storeId}/catalog/activity-logs/`);

export const deleteProduct = (storeId, productId) => api.delete(`/stores/${storeId}/products/${productId}/`);

export const resetProductSyncStatus = (storeId, productId) =>
    api.post(`/stores/${storeId}/products/${productId}/reset_sync_status/`);

/** Patch editable fields on a ProductMapping (currently pack_qty / prep_fees /
 *  shipping_fees for the Fixed pricing method). Partial update — backend
 *  serializer validates that all three are present when the matched tier is
 *  ``fixed``.
 */
export const updateProductMapping = (storeId, productId, patch) =>
    api.patch(`/stores/${storeId}/products/${productId}/`, patch);

export const clearCatalog = (storeId) => api.delete(`/stores/${storeId}/catalog/clear/`);

/** Reset listings to Pending. scope: 'all' | 'failed' | 'scraped' | 'needs_attention'. Does not start scraping. */
/** ``vendorId`` null/empty = every vendor; otherwise only that vendor's listings. */
export const resetCatalogListingsPending = (storeId, scope = 'all', vendorId = null) =>
    api.post(`/stores/${storeId}/catalog/reset-pending/`, {
        confirm: true,
        scope,
        ...(vendorId ? { vendor_id: vendorId } : {}),
    });

/** @deprecated use resetCatalogListingsPending(storeId, 'all') */
export const resetAllCatalogListingsPending = (storeId) =>
    resetCatalogListingsPending(storeId, 'all');

/** List upload history for a store */
export const getCatalogUploads = (storeId, config = {}) =>
    api.get(`/stores/${storeId}/catalog/uploads/`, {
        timeout: 90_000,
        ...config,
    });

/** Get upload detail with rows */
export const getCatalogUploadDetail = (storeId, uploadId) =>
    api.get(`/stores/${storeId}/catalog/uploads/${uploadId}/`);

/** Delete catalog upload and linked product mappings */
export const deleteCatalogUpload = (storeId, uploadId) =>
    api.delete(`/stores/${storeId}/catalog/uploads/${uploadId}/delete/`);

/** Download original catalog file (reconstructed CSV) via the detail endpoint */
export const downloadCatalogUploadFile = (storeId, uploadId, filename) => {
    const safeName = (filename || 'catalog').replace(/\.[^/.]+$/, '');
    return apiDownload(api, `/stores/${storeId}/catalog/uploads/${uploadId}/`, {
        params: { action: 'download' },
        fallbackFilename: `${safeName}.csv`,
        mimeType: 'text/csv',
    });
};

/** Download failed catalog upload rows as CSV. */
export const downloadCatalogUploadErrors = (storeId, uploadId) =>
    apiDownload(api, `/stores/${storeId}/catalog/uploads/${uploadId}/errors/`, {
        fallbackFilename: `upload_errors_${uploadId}.csv`,
        mimeType: 'text/csv',
    });

/** Store-scoped upload. Creates CatalogUpload + rows. Run Sync catalog (triggerCatalogSync) separately to create ProductMappings. */
export const uploadCatalog = (file, storeId) => {
    const formData = new FormData();
    formData.append('file', file);
    if (!storeId) throw new Error('Select a store first');
    return api.post(`/stores/${storeId}/catalog/upload/`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

/** Poll a Celery job via the existing sync-job-status endpoint.
 *  Tolerates transient network errors while polling — a single nginx/HTTP2
 *  hiccup must not kill a long-running scrape (and cause the outer layer to
 *  spawn a duplicate Celery task). Only rejects when the task itself fails,
 *  MAX_POLL_FAILS consecutive polls error at the network level, or the total
 *  wait exceeds maxWaitMs.
 *  Rejects with code='NO_WORKER' if the task stays pending longer than
 *  workerGraceMs (Celery not running). */
function pollCeleryJob(storeId, jobId, { intervalMs = 3500, maxWaitMs = 600000, workerGraceMs = 10000 } = {}) {
    const start = Date.now();
    const MAX_POLL_FAILS = 6;
    let sawStarted = false;
    let consecutiveFails = 0;
    return new Promise((resolve, reject) => {
        const poll = () => {
            api.get(`/stores/${storeId}/sync/jobs/${jobId}/`)
                .then((res) => {
                    consecutiveFails = 0;
                    const d = res.data;
                    if (d.status !== 'pending') sawStarted = true;
                    if (d.ready) {
                        if (d.successful) return resolve(d.result);
                        return reject(new Error(d.error || 'Task failed'));
                    }
                    if (!sawStarted && Date.now() - start > workerGraceMs) {
                        const err = new Error('No Celery worker detected, falling back to inline.');
                        err.code = 'NO_WORKER';
                        return reject(err);
                    }
                    if (Date.now() - start > maxWaitMs) {
                        return reject(new Error('Task timed out.'));
                    }
                    setTimeout(poll, intervalMs);
                })
                .catch((err) => {
                    const isNetErr = !err.response || err.code === 'ERR_NETWORK' || err.message === 'Network Error';
                    if (isNetErr && consecutiveFails < MAX_POLL_FAILS && Date.now() - start < maxWaitMs) {
                        consecutiveFails += 1;
                        return setTimeout(poll, intervalMs);
                    }
                    return reject(err);
                });
        };
        poll();
    });
}

function runWithCeleryFallback(
    url,
    body,
    storeId,
    { forbidInlineFallback = false, skipJobPoll = false } = {},
) {
    return api.post(url, body, { timeout: 600000 })
        .then((res) => {
            if (skipJobPoll || !res.data?.job_id) {
                return res;
            }
            return pollCeleryJob(storeId, res.data.job_id).then((result) => ({ data: result }));
        })
        .catch((err) => {
            const transient =
                err.code === 'NO_WORKER' ||
                !err.response ||
                err.response?.status >= 500;
            if (!body.run_inline && forbidInlineFallback && transient) {
                const msg =
                    err.code === 'NO_WORKER'
                        ? 'Background worker is not running. Store-wide vendor scrape must run in Celery. Start the worker and try again.'
                        : (err.response?.data?.detail ||
                              err.response?.data?.error ||
                              err.message ||
                              'Request failed.');
                const wrapped = new Error(msg);
                wrapped.response = err.response;
                wrapped.code = err.code;
                throw wrapped;
            }
            const shouldFallback =
                !body.run_inline &&
                !forbidInlineFallback &&
                transient;
            if (shouldFallback) {
                return api.post(url, { ...body, run_inline: true }, { timeout: 600000 });
            }
            throw err;
        });
}

/** Sync catalog: create Product + ProductMapping from upload. Tries async (Celery) first, falls back to inline. */
export const triggerCatalogSync = (storeId, runInline = false, uploadId = null, options = {}) => {
    const body = {
        run_inline: runInline,
        auto_scrape: options.autoScrape !== false,
    };
    if (uploadId) body.upload_id = uploadId;
    if (options.replaceStoreCatalog === true) {
        body.replace_store_catalog = true;
    }
    return runWithCeleryFallback(`/stores/${storeId}/catalog/sync/`, body, storeId);
};

/** Scrape: async via Celery only; UI polls /catalog/scrape/progress/ (never poll /sync/jobs/). */
export const triggerCatalogScrape = (storeId, runInline = false, uploadId = null, vendorId = null) => {
    const body = { run_inline: runInline };
    if (uploadId) body.upload_id = uploadId;
    if (vendorId) body.vendor_id = vendorId;
    const storeWide = !uploadId;
    return runWithCeleryFallback(`/stores/${storeId}/catalog/scrape/`, body, storeId, {
        forbidInlineFallback: storeWide,
        skipJobPoll: true,
    });
};

/**
 * Live scrape progress for a store. GET {VITE_API_URL}/stores/{storeId}/catalog/scrape/progress/
 * (storeId must be the store UUID). Used by the Catalog UI for the server scrape strip and HEB tracking.
 */
export const getScrapeProgress = (storeId) =>
    api.get(`/stores/${storeId}/catalog/scrape/progress/`, { timeout: 90_000 });

/** Live Manual sync (marketplace push) progress — poll like scrape progress. */
export const getPushListingsProgress = (storeId) =>
    api.get(`/stores/${storeId}/catalog/push-listings/progress/`, { timeout: 90_000 });

/**
 * Stop running price checks: pending jobs from your computer (HEB, etc.) and/or
 * fetches running on our servers. Safe to call when nothing is running.
 */
/** ``vendorId`` stops only that vendor's scrape; null stops every running scrape of the store. */
export const cancelCatalogScrape = (storeId, vendorId = null) =>
    api.post(`/stores/${storeId}/catalog/scrape/cancel/`, vendorId ? { vendor_id: vendorId } : {});

/** Stop Manual sync (marketplace push). Safe to call when nothing is running. */
export const cancelCatalogPushListings = (storeId) =>
    api.post(`/stores/${storeId}/catalog/push-listings/cancel/`, {});

/** Map store row from /catalog/stores/ to a catalog sample CSV kind. */
export const CATALOG_TEMPLATE_KINDS = ['reverb', 'walmart', 'sears', 'kogan', 'mydeal', 'etsy', 'shopify'];

export const resolveMarketplaceTemplateKind = (store) => {
    if (!store) return '';
    const c = String(store.marketplace_code || '').trim().toLowerCase();
    if (CATALOG_TEMPLATE_KINDS.includes(c)) return c;
    const n = String(store.marketplace_name || '').trim().toLowerCase();
    if (n.includes('walmart')) return 'walmart';
    if (n.includes('sears')) return 'sears';
    if (n.includes('reverb')) return 'reverb';
    if (n.includes('kogan')) return 'kogan';
    if (n.includes('mydeal') || n === 'woolworths' || n === 'wmp') return 'mydeal';
    if (n.includes('etsy')) return 'etsy';
    if (n.includes('shopify')) return 'shopify';
    return '';
};

export const downloadSampleTemplate = (storeId = null, marketplaceKind = '', action = 'catalog') => {
    const params = {};
    if (storeId) params.store_id = storeId;
    const kind = String(marketplaceKind || '').trim().toLowerCase();
    if (CATALOG_TEMPLATE_KINDS.includes(kind)) params.marketplace = kind;
    const act = String(action || 'catalog').trim().toLowerCase();
    if (act === 'delete') params.action = 'delete';
    params._cb = String(Date.now());
    const fallback = act === 'delete'
        ? (kind && CATALOG_TEMPLATE_KINDS.includes(kind)
            ? `catalog_delete_template_${kind}.csv`
            : 'catalog_delete_template.csv')
        : (kind && CATALOG_TEMPLATE_KINDS.includes(kind)
            ? `catalog_upload_template_${kind}.csv`
            : 'catalog_upload_template.csv');
    return apiDownload(api, '/catalog/sample-template/', {
        params,
        fallbackFilename: fallback,
        mimeType: 'text/csv',
    });
};

/** Export active product mappings as CSV. Optional sync_status filter (e.g. failed). */
export const exportCatalogProducts = (storeId, { syncStatus } = {}) =>
    apiDownload(api, `/stores/${storeId}/products/export/`, {
        params: syncStatus ? { sync_status: syncStatus } : undefined,
        fallbackFilename: `catalog_export_${storeId}.csv`,
        mimeType: 'text/csv',
    });

/** Sears manual sync of a large catalog can run overnight — keep polling until Celery finishes. */
const PUSH_LISTINGS_MAX_WAIT_MS = 24 * 60 * 60 * 1000;

/**
 * Poll Celery job status until ready.
 * @param {object} options
 * @param {boolean} [options.queuedJob=false] When true, the server returned job_id (task is
 *   enqueued). Pending only means waiting in queue — never treat that as "no worker".
 * @param {function} [options.onPoll] Called each poll with { status, elapsedMs, ready }.
 */
function pollCatalogCeleryJob(
    storeId,
    jobId,
    {
        intervalMs = 3500,
        maxWaitMs = 600000,
        workerGraceMs = 10000,
        queuedJob = false,
        onPoll = null,
    } = {},
) {
    const start = Date.now();
    const MAX_POLL_FAILS = 6;
    let sawStarted = false;
    let consecutiveFails = 0;
    return new Promise((resolve, reject) => {
        const poll = () => {
            api.get(`/stores/${storeId}/catalog/jobs/${jobId}/`)
                .then((res) => {
                    consecutiveFails = 0;
                    const d = res.data;
                    const elapsedMs = Date.now() - start;
                    if (d.status !== 'pending') sawStarted = true;
                    if (typeof onPoll === 'function') {
                        onPoll({ status: d.status, elapsedMs, ready: d.ready });
                    }
                    if (d.ready) {
                        if (d.successful) return resolve(d.result);
                        return reject(new Error(d.error || 'Task failed'));
                    }
                    if (!queuedJob && !sawStarted && elapsedMs > workerGraceMs) {
                        const err = new Error('No Celery worker detected, falling back to inline.');
                        err.code = 'NO_WORKER';
                        return reject(err);
                    }
                    if (elapsedMs > maxWaitMs) {
                        const err = new Error(
                            queuedJob
                                ? 'Manual sync is still running on the server but this page stopped waiting. '
                                  + 'Check Activity for progress — do not start another Manual sync.'
                                : 'Task timed out.',
                        );
                        err.code = 'POLL_TIMEOUT';
                        return reject(err);
                    }
                    setTimeout(poll, intervalMs);
                })
                .catch((err) => {
                    const isNetErr = !err.response || err.code === 'ERR_NETWORK' || err.message === 'Network Error';
                    if (isNetErr && consecutiveFails < MAX_POLL_FAILS && Date.now() - start < maxWaitMs) {
                        consecutiveFails += 1;
                        return setTimeout(poll, intervalMs);
                    }
                    return reject(err);
                });
        };
        poll();
    });
}

function runCatalogJobPost(url, body, storeId, options = {}) {
    const {
        forbidInlineFallback = false,
        workerGraceMs = 10000,
        intervalMs = 3500,
        maxWaitMs = 600000,
        queuedJob = false,
        onPoll = null,
    } = options;

    return api.post(url, body, { timeout: 120000 })
        .then((res) => {
            if (res.data?.job_id) {
                return pollCatalogCeleryJob(storeId, res.data.job_id, {
                    intervalMs,
                    maxWaitMs,
                    workerGraceMs,
                    queuedJob: true,
                    onPoll,
                }).then((result) => ({ data: result, meta: res.data }));
            }
            return res;
        })
        .catch((err) => {
            const transient =
                err.code === 'NO_WORKER' ||
                !err.response ||
                err.response?.status >= 500;
            if (!body.run_inline && forbidInlineFallback && transient) {
                const msg =
                    err.code === 'NO_WORKER'
                        ? 'Background sync worker is not running. Manual sync must run on celery_worker_sync. Ask your admin to start it, then try again.'
                        : (err.response?.data?.error ||
                              err.response?.data?.detail ||
                              err.message ||
                              'Manual sync failed. Try again in a moment.');
                const wrapped = new Error(msg);
                wrapped.response = err.response;
                wrapped.code = err.code;
                throw wrapped;
            }
            const shouldFallback = !body.run_inline && !forbidInlineFallback && transient;
            if (shouldFallback) {
                return api.post(url, { ...body, run_inline: true }, { timeout: 600000 });
            }
            throw err;
        });
}

/** withVendors: also return `vendors` — each vendor's price/inventory row counts (plus `unmapped`). */
export const getMydealTemplateStatus = (storeId, { withVendors = false } = {}) =>
    api.get(`/stores/${storeId}/mydeal/templates/status/`, {
        params: withVendors ? { vendors: 1 } : undefined,
    });

/** kind: price | inventory | zip (ZIP with one or both Mydeal CSV templates) */
export const uploadMydealTemplate = (storeId, kind, file) => {
    const form = new FormData();
    form.append('file', file);
    form.append('kind', kind);
    return api.post(`/stores/${storeId}/mydeal/templates/upload/`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

/** MyDeal "Upload the file on the Marketplace": runs done by the inventory bot laptop. */
export const listMydealUploadRuns = (storeId) =>
    api.get(`/stores/${storeId}/mydeal/upload-runs/`);

/** vendors: vendor ids (or 'unmapped'); kinds: ['inventory', 'price'] */
export const startMydealUploadRun = (storeId, { vendors, kinds, dryRun = false }) =>
    api.post(`/stores/${storeId}/mydeal/upload-runs/`, { vendors, kinds, dry_run: dryRun });

export const getMydealUploadRun = (storeId, runId) =>
    api.get(`/stores/${storeId}/mydeal/upload-runs/${runId}/`);

export const cancelMydealUploadRun = (storeId, runId) =>
    api.post(`/stores/${storeId}/mydeal/upload-runs/${runId}/cancel/`);

/**
 * type: price | inventory | both | by_vendor (ZIP with a folder per vendor).
 * vendor: optional vendor id or 'unmapped' — only that vendor's rows (price | inventory | both).
 */
export const downloadMydealTemplates = (storeId, type = 'both', vendor = null) => {
    const fallback = type === 'price'
        ? 'Mydeal-Price-Template.csv'
        : type === 'inventory'
            ? 'Mydeal-Inventory-Template.csv'
            : type === 'by_vendor'
                ? 'Mydeal-Templates-by-Vendor.zip'
                : 'Mydeal-Templates.zip';
    const mime = type === 'price' || type === 'inventory' ? 'text/csv' : 'application/zip';
    const params = vendor ? { type, vendor } : { type };
    return apiDownload(api, `/stores/${storeId}/mydeal/templates/export/`, {
        params,
        fallbackFilename: fallback,
        mimeType: mime,
    });
};

const OFS_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

/** Temporary OFS: the store's current hold file, or has_file false. */
export const getTemporaryOfs = (storeId) =>
    api.get(`/stores/${storeId}/mydeal/temporary-ofs/`);

/** Replace the store's Temporary OFS workbook. Add holds the SKU at inventory 0. */
export const uploadTemporaryOfs = (storeId, file) => {
    const form = new FormData();
    form.append('file', file);
    return api.post(`/stores/${storeId}/mydeal/temporary-ofs/`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

export const downloadTemporaryOfsTemplate = (storeId) =>
    apiDownload(api, `/stores/${storeId}/mydeal/temporary-ofs/template/`, {
        fallbackFilename: 'Temporary-OFS-template.xlsx',
        mimeType: OFS_XLSX,
    });

export const downloadTemporaryOfsFile = (storeId, filename) =>
    apiDownload(api, `/stores/${storeId}/mydeal/temporary-ofs/file/`, {
        fallbackFilename: filename || 'Temporary-OFS.xlsx',
        mimeType: OFS_XLSX,
    });

/**
 * Push scraped/synced listings to marketplace (no vendor scrape).
 * Always Celery when runInline is false — never inline (avoids Gunicorn 120s kill on large catalogs).
 * @param {object} [options]
 * @param {function} [options.onPoll] Progress callback while waiting for Celery.
 */
export const triggerCatalogPushListings = (storeId, runInline = false, options = {}) =>
    runCatalogJobPost(
        `/stores/${storeId}/catalog/push-listings/`,
        {
            run_inline: runInline,
            ...(options.vendorId ? { vendor_id: options.vendorId } : {}),
        },
        storeId,
        {
            forbidInlineFallback: !runInline,
            maxWaitMs: PUSH_LISTINGS_MAX_WAIT_MS,
            onPoll: options.onPoll,
        },
    );

/** Emergency: zero stock everywhere, deactivate store + schedule. Requires confirm: true on server. */
export const triggerCatalogCriticalZero = (storeId, runInline = false) =>
    runCatalogJobPost(
        `/stores/${storeId}/catalog/critical-zero/`,
        { confirm: true, run_inline: runInline },
        storeId,
    );

/** Zero stock for failed / needs_attention listings only; store stays active. */
export const triggerCatalogFailedZero = (storeId, runInline = false) =>
    runCatalogJobPost(
        `/stores/${storeId}/catalog/failed-zero/`,
        { confirm: true, run_inline: runInline },
        storeId,
    );
