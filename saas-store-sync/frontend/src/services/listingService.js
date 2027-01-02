import api from './api';
import { apiDownload } from '../utils/downloadFile';

// --- Managed store listings ---
export const getListings = (storeId, params) => api.get(`/stores/${storeId}/listings/`, { params });

/** Paginated Inventory management list (default 10 per page). All rows stay in DB. */
export const getInventoryListings = async (storeId, options = {}) => {
    const page = Math.max(1, options.page || 1);
    const pageSize = Math.max(1, Math.min(100, options.pageSize || 10));
    const params = {
        view: 'inventory',
        page,
        page_size: pageSize,
    };
    const search = (options.search || '').trim();
    if (search) params.search = search;
    const syncStatus = (options.syncStatus || '').trim();
    if (syncStatus && syncStatus !== 'all') params.sync_status = syncStatus;

    const res = await api.get(`/stores/${storeId}/listings/`, { params });
    const d = res.data;
    const results = Array.isArray(d?.results) ? d.results : Array.isArray(d) ? d : [];
    const count = Number.isFinite(d?.count) ? d.count : results.length;
    return {
        data: results,
        count,
        page,
        pageSize,
        totalPages: Math.max(1, Math.ceil(count / pageSize) || 1),
        scrapeableCount: Number.isFinite(d?.scrapeable_count) ? d.scrapeable_count : null,
        next: d?.next || null,
        previous: d?.previous || null,
    };
};

/** Paginated Created products list (default 10 per page). */
export const getCreatedListings = async (storeId, options = {}) => {
    const page = Math.max(1, options.page || 1);
    const pageSize = Math.max(1, Math.min(100, options.pageSize || 10));
    const params = {
        view: 'created',
        page,
        page_size: pageSize,
    };
    if (options.status === 'ready') params.status = 'ready';
    if (options.errors) params.errors = '1';

    const res = await api.get(`/stores/${storeId}/listings/`, { params });
    const d = res.data;
    const results = Array.isArray(d?.results) ? d.results : Array.isArray(d) ? d : [];
    const count = Number.isFinite(d?.count) ? d.count : results.length;
    return {
        data: results,
        count,
        page,
        pageSize,
        totalPages: Math.max(1, Math.ceil(count / pageSize) || 1),
        publishableCount: Number.isFinite(d?.publishable_count) ? d.publishable_count : null,
        publishJob: d?.publish_job && typeof d.publish_job === 'object' ? d.publish_job : null,
        next: d?.next || null,
        previous: d?.previous || null,
    };
};

export const createListing = (storeId, data) => api.post(`/stores/${storeId}/listings/`, data);
export const getListing = (storeId, listingId) => api.get(`/stores/${storeId}/listings/${listingId}/`);
export const updateListing = (storeId, listingId, data) => api.put(`/stores/${storeId}/listings/${listingId}/`, data);
export const deleteListing = (storeId, listingId) => api.delete(`/stores/${storeId}/listings/${listingId}/`);

const publishJobStorageKey = (storeId) => `listing-publish-job:${storeId}`;

export function persistListingPublishJob(storeId, jobId) {
    try {
        if (jobId) sessionStorage.setItem(publishJobStorageKey(storeId), String(jobId));
        else sessionStorage.removeItem(publishJobStorageKey(storeId));
    } catch {
        /* private mode / disabled storage */
    }
}

export function readListingPublishJob(storeId) {
    try {
        return sessionStorage.getItem(publishJobStorageKey(storeId)) || '';
    } catch {
        return '';
    }
}

/** Live Created-products publish banner (survives reload and leaving the page). */
export const getListingPublishProgress = (storeId) =>
    api.get(`/stores/${storeId}/listings/publish/progress/`);

/** Push READY/FAILED created listings to the marketplace; optionally only specific ids. */
export const publishListings = (storeId, listingIds = null) =>
    api.post(
        `/stores/${storeId}/listings/publish/`,
        listingIds ? { listing_ids: listingIds } : {},
        { timeout: 180_000 },
    ).then((res) => {
        const jobId = res.data?.job_id;
        if (jobId) persistListingPublishJob(storeId, jobId);
        return res;
    });

export const bulkUploadListings = (storeId, file, action = 'create', deleteScope = '') => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('action', action);
    if (deleteScope) fd.append('delete_scope', deleteScope);
    return api.post(`/stores/${storeId}/listings/bulk-upload/`, fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: 180_000,
    });
};

export const downloadListingTemplate = (storeId, action = 'create', extraParams = {}, filename) => {
    const fallbackFilename = filename || `listing_template_${action}.csv`;
    const xlsx = String(fallbackFilename).toLowerCase().endsWith('.xlsx');
    const mimeType = xlsx
        ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        : 'text/csv';
    const hierarchies = extraParams.hierarchies;
    if (hierarchies) {
        const codes = String(hierarchies).split(',').map((code) => code.trim()).filter(Boolean);
        return apiDownload(api, `/stores/${storeId}/listings/template/`, {
            method: 'post',
            data: { action, hierarchies: codes },
            fallbackFilename,
            mimeType,
            timeout: 300_000,
        });
    }
    return apiDownload(api, `/stores/${storeId}/listings/template/`, {
        params: { action, ...extraParams },
        fallbackFilename,
        mimeType,
        ...(extraParams.scope ? { timeout: 300_000 } : {}),
    });
};

/** Upload listing photo files; returns { urls: string[], photos: [...] }. */
export const uploadListingPhotos = (storeId, files) => {
    const fd = new FormData();
    const list = Array.from(files || []);
    list.forEach((file) => fd.append('photos', file));
    return api.post(`/stores/${storeId}/listings/photos/`, fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

/** Reverb category catalog (uuid + full_name). Optional search `q`. */
export const getReverbCategories = (storeId, q = '') =>
    api.get(`/stores/${storeId}/listings/reverb/categories/`, {
        params: q ? { q } : {},
    });

/** Reverb condition catalog (uuid + display name). */
export const getReverbConditions = (storeId) =>
    api.get(`/stores/${storeId}/listings/reverb/conditions/`);

/** Bunnings Mirakl H11 category tree. Optional search `q`. */
export const getBunningsCategories = (storeId, q = '') =>
    api.get(`/stores/${storeId}/listings/bunnings/categories/`, {
        params: q ? { q } : {},
    });

/** Bunnings logistic classes for offer shipping. */
export const getBunningsLogistics = (storeId) =>
    api.get(`/stores/${storeId}/listings/bunnings/logistics/`);

/** Bunnings OR23 carrier codes for the shipping modal. */
/** Reverb shipping provider names for the Ship form (GET /api/shipping/providers). */
export const getReverbShippingProviders = (storeId) =>
    api.get(`/stores/${storeId}/listings/reverb/shipping-providers/`);

export const getBunningsCarriers = (storeId) =>
    api.get(`/stores/${storeId}/listings/bunnings/carriers/`);

/** Bunnings PM11 required/recommended attributes for a hierarchy code. */
export const getBunningsAttributes = (storeId, hierarchy = '') =>
    api.get(`/stores/${storeId}/listings/bunnings/attributes/`, {
        params: hierarchy ? { hierarchy } : {},
    });

/** Scrape vendor URLs on managed listings → update local price/stock. */
export const scrapeListings = (storeId, listingIds = null, vendorCode = null) => {
    const body = {};
    if (listingIds) body.listing_ids = listingIds;
    if (vendorCode) body.vendor_code = vendorCode;
    return api.post(`/stores/${storeId}/listings/scrape/`, body);
};

/** Live managed-listing scrape progress (processed / total). */
export const getListingScrapeProgress = (storeId) =>
    api.get(`/stores/${storeId}/listings/scrape/progress/`);

/** Stop a running managed-listing scrape. Safe to call when nothing is running. */
export const cancelListingScrape = (storeId) =>
    api.post(`/stores/${storeId}/listings/scrape/cancel/`, {});

/** Live Inventory Manual sync banner (survives reload and leaving the page). */
export const getListingInventoryPushProgress = (storeId) =>
    api.get(`/stores/${storeId}/listings/push-inventory/progress/`);

/** Push local price/stock to marketplace for already-uploaded listings. */
export const pushListingInventory = (storeId, listingIds = null, vendorCode = null) => {
    const body = {};
    if (listingIds) body.listing_ids = listingIds;
    if (vendorCode) body.vendor_code = vendorCode;
    return api.post(`/stores/${storeId}/listings/push-inventory/`, body);
};

/** Reset inventory sync status to pending. scope: failed | scraped | all */
export const resetListingInventory = (storeId, scope = 'failed') =>
    api.post(`/stores/${storeId}/listings/reset-inventory/`, { scope });

/** Critical inventory. action: 'zero_inventory' (all + deactivate) | 'failed_zero' (failed only). */
export const criticalZeroListingInventory = (storeId, action = 'zero_inventory') =>
    api.post(`/stores/${storeId}/listings/critical-inventory/`, { action });

/** Download managed inventory Excel. */
export const exportListingInventory = (storeId, syncStatus = '') =>
    apiDownload(api, `/stores/${storeId}/listings/inventory-export/`, {
        params: syncStatus ? { sync_status: syncStatus } : {},
        fallbackFilename: 'managed_inventory.xlsx',
        mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    });

/** Managed upload history. scope: 'history' (default) | 'logs' | 'all' */
export const getListingUploads = (storeId, { scope = 'history' } = {}) =>
    api.get(`/stores/${storeId}/listings/uploads/`, { params: { scope } });

/** Live marketplace SKU check (Lasoo / Reverb managed stores). */
export const lookupListingOnMarketplace = (storeId, sku) =>
    api.get(`/stores/${storeId}/listings/marketplace-lookup/`, {
        params: { sku },
    });

/** Max SKUs for one bulk check run. */
export const MARKETPLACE_LOOKUP_MAX = 2000;

function marketplaceLookupFormData(file) {
    const fd = new FormData();
    fd.append('file', file);
    // Do not set Content-Type manually — browser must add the multipart boundary.
    return fd;
}

/** Start background bulk marketplace SKU check (survives leaving the page). */
export const startMarketplaceLookupJob = (storeId, { skus, text, file, allListings } = {}) => {
    if (file) {
        return api.post(
            `/stores/${storeId}/listings/marketplace-lookup/`,
            marketplaceLookupFormData(file),
        );
    }
    return api.post(`/stores/${storeId}/listings/marketplace-lookup/`, {
        skus: skus || undefined,
        text: text || undefined,
        all_listings: allListings ? true : undefined,
        source: allListings ? 'store' : undefined,
    });
};

/** Poll background marketplace check status. */
export const getMarketplaceLookupProgress = (storeId) =>
    api.get(`/stores/${storeId}/listings/marketplace-lookup/progress/`);

/** Cancel an in-flight marketplace check (partial results remain downloadable). */
export const cancelMarketplaceLookupJob = (storeId) =>
    api.post(`/stores/${storeId}/listings/marketplace-lookup/cancel/`);

/** Download CSV for the latest marketplace check results. */
export const downloadMarketplaceLookupJobCsv = (storeId) =>
    apiDownload(api, `/stores/${storeId}/listings/marketplace-lookup/download/`, {
        fallbackFilename: 'marketplace_sku_check.csv',
        mimeType: 'text/csv',
    });

/** @deprecated Prefer startMarketplaceLookupJob — kept for compatibility. */
export async function bulkLookupListingsOnMarketplace(storeId, payload = {}) {
    return startMarketplaceLookupJob(storeId, payload);
}

/** Excel of Mirakl errors for Bunnings products that were not created. */
export const downloadBunningsErrorReport = (storeId, listingId = '') =>
    apiDownload(api, `/stores/${storeId}/listings/bunnings/error-report/`, {
        params: listingId ? { listing: listingId } : undefined,
        fallbackFilename: 'bunnings-not-created.xlsx',
        mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    });

/** Download failed rows from a managed Upload history entry as Excel. */
export const downloadListingUploadErrors = (storeId, uploadId, filename = '') => {
    const base = (filename || 'upload').replace(/\.[^.]+$/, '') || 'upload';
    return apiDownload(api, `/stores/${storeId}/listings/uploads/${uploadId}/errors/`, {
        fallbackFilename: `${base}_errors.xlsx`,
        mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    });
};

/** Export all rows from a managed Upload history entry as Excel. */
export const exportListingUpload = (storeId, uploadId, filename = '') => {
    const base = (filename || 'upload').replace(/\.[^.]+$/, '') || 'upload';
    return apiDownload(api, `/stores/${storeId}/listings/uploads/${uploadId}/export/`, {
        fallbackFilename: `${base}_export.xlsx`,
        mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    });
};

/**
 * Delete a managed Upload history entry.
 * @param {{ deleteSystem?: boolean, deleteMarketplace?: boolean }} options
 */
export const deleteListingUpload = (storeId, uploadId, { deleteSystem = false, deleteMarketplace = false } = {}) =>
    api.delete(`/stores/${storeId}/listings/uploads/${uploadId}/`, {
        data: {
            delete_system: !!deleteSystem,
            delete_marketplace: !!deleteMarketplace,
        },
    });

// --- Orders ---
export const getOrders = (storeId, { refresh = false } = {}) =>
    api.get(`/stores/${storeId}/orders/`, { params: refresh ? { refresh: 1 } : {} });
export const createTestOrder = (storeId) => api.post(`/stores/${storeId}/orders/test/`);
/** Orders Sheet: save typed/pasted cells [{ order_id, field, value }] (value null = back to the marketplace value). */
export const saveOrdersSheet = (storeId, changes) => api.post(`/stores/${storeId}/orders/sheet/`, { changes });
/** Auto Purchasing: ask the worker laptop to download the marketplace orders file (Fetch). */
export const startOrdersFetch = (storeId) => api.post(`/stores/${storeId}/orders/fetch-file/`);
/** Auto Purchasing: latest Fetch job and whether a laptop is online. */
export const getOrdersFetch = (storeId) => api.get(`/stores/${storeId}/orders/fetch-file/`);
/** Auto Purchasing: buy this order through the store's Auto buying vendor (Process). */
export const processOrderPurchase = (storeId, orderId, { force = false } = {}) =>
    api.post(`/stores/${storeId}/orders/${orderId}/process/`, force ? { force: true } : {});
/** Auto Purchasing: stop the laptop run that is buying this order (the bot is killed). */
export const stopOrderPurchase = (storeId, orderId) => api.post(`/stores/${storeId}/orders/${orderId}/stop/`);
/** Auto Purchasing: save the vendor order number typed for a purchased order. */
export const setVendorOrderNumber = (storeId, orderId, vendorOrderNumber) =>
    api.post(`/stores/${storeId}/orders/${orderId}/vendor-order-number/`, { vendor_order_number: vendorOrderNumber });
/** Auto Purchasing: the laptop finds a processed order's vendor order number in the vendor's order list. */
export const recheckOrderId = (storeId, orderId) => api.post(`/stores/${storeId}/orders/${orderId}/recheck-order-id/`);
/** Tracking Bot: read tracking for every purchased order not yet tracked (whole store). */
export const getStoreTracking = (storeId, orderIds = null) =>
    api.post(`/stores/${storeId}/orders/get-tracking/`, orderIds ? { order_ids: orderIds } : {});
/** Tracking Bot: read the tracking of one purchased order. */
export const getOrderTracking = (storeId, orderId) => api.post(`/stores/${storeId}/orders/${orderId}/get-tracking/`);
/** Replace a tracking number (tracking_id) or add one: { tracking_id, tracking_number, carrier }. */
export const saveOrderTracking = (storeId, orderId, data) => api.post(`/stores/${storeId}/orders/${orderId}/tracking/`, data);
/** Tracking Bot: upload one tracking number (tracking_id) to the Kogan / Big W order and check it there. */
export const uploadOrderTracking = (storeId, orderId, trackingId) =>
    api.post(`/stores/${storeId}/orders/${orderId}/upload-tracking/`, { tracking_id: trackingId });
/** Upload tracking (top of the Orders page): what is ready to upload and what is not, with the reason. */
export const getUploadTrackingPlan = (storeId) => api.get(`/stores/${storeId}/orders/upload-tracking/`);
/** Upload tracking: one Tracking Bot job uploads these ready numbers (tracking ids) to Kogan / Big W. */
export const startUploadTracking = (storeId, trackingIds) =>
    api.post(`/stores/${storeId}/orders/upload-tracking/`, { tracking_ids: trackingIds });
/** Couriers for Upload tracking: the marketplace courier for each carrier Amazon shows. */
export const getTrackingCouriers = (storeId) => api.get(`/stores/${storeId}/orders/tracking-couriers/`);
export const saveTrackingCouriers = (storeId, rows) => api.post(`/stores/${storeId}/orders/tracking-couriers/`, { rows });
/** Mark as purchased: the user bought the order by hand and types the vendor order number. */
export const markOrderPurchased = (storeId, orderId, vendorOrderNumber) =>
    api.post(`/stores/${storeId}/orders/${orderId}/mark-purchased/`, { vendor_order_number: vendorOrderNumber });
/** Add item ID: [{ sku, item }] with the Amazon ASIN or eBay item number of the order's items that are not mapped. */
export const saveOrderItemLinks = (storeId, orderId, items) =>
    api.post(`/stores/${storeId}/orders/${orderId}/item-links/`, { items });
/** "Uploaded on marketplace" tickbox: tick (uploaded = true) or untick one tracking number. */
export const markTrackingUploaded = (storeId, orderId, trackingId, uploaded = true) => (uploaded
    ? api.post(`/stores/${storeId}/orders/${orderId}/mark-uploaded/`, { tracking_id: trackingId })
    : api.delete(`/stores/${storeId}/orders/${orderId}/mark-uploaded/`, { params: { tracking_id: trackingId } }));
/** Auto Purchasing: buy every order that is in profit with no errors. */
/** ``orderIds``: Process selected (only those ready to buy are sent). */
export const processAllOrders = (storeId, vendor = '', orderIds = null) => api.post(
    `/stores/${storeId}/orders/process-all/`, { ...(vendor ? { vendor } : {}), ...(orderIds ? { order_ids: orderIds } : {}) },
);
/** Orders of the user's deleted stores (kept 7 days) and linking them to this store. */
export const getDetachedOrders = (storeId) => api.get(`/stores/${storeId}/orders/detached/`);
export const linkDetachedOrders = (storeId, storeName, marketplace = '') =>
    api.post(`/stores/${storeId}/orders/detached/`, { store_name: storeName, marketplace });
/** Auto Purchasing: re-run the stock / profit check for one order, or every open order when orderId is omitted. */
export const recheckOrderPurchase = (storeId, orderId = null, orderIds = null) =>
    api.post(orderId
        ? `/stores/${storeId}/orders/${orderId}/purchase-check/`
        : `/stores/${storeId}/orders/purchase-check/`, orderIds ? { order_ids: orderIds } : {});
/**
 * Auto Purchasing: upload a Kogan (.xlsx) or BigW (.csv) orders file into this store's orders.
 * ``history``: complete orders kept for the record (with Vendor Order ID / Tracking Number / Carrier, or the
 * sheet of Export Excel for Reverb and Etsy stores).
 * ``today``: the whole marketplace file; only orders dated today in the store's time are added.
 */
export const importOrdersFile = (storeId, file, { history = false, today = false } = {}) => {
    const fd = new FormData();
    fd.append('file', file);
    if (history) fd.append('history', '1');
    if (today) fd.append('today', '1');
    return api.post(`/stores/${storeId}/orders/import-file/`, fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};
/** Reverb and Etsy stores: the sheet of Export Excel with one example row, to fill in and upload as order history. */
export const downloadOrdersTemplate = (storeId) =>
    apiDownload(api, `/stores/${storeId}/orders/export/`, {
        params: { template: 1 },
        fallbackFilename: 'orders_template.xlsx',
        mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    });
export const submitOrderShipping = (storeId, orderId, data) =>
    api.post(`/stores/${storeId}/orders/${orderId}/shipping/`, data);
export const completeOrderShipping = (storeId, orderId) =>
    api.post(`/stores/${storeId}/orders/${orderId}/shipping/complete/`);
export const cancelOrder = (storeId, orderId, data = {}) =>
    api.post(`/stores/${storeId}/orders/${orderId}/cancel/`, data);
export const partialRefundOrder = (storeId, orderId, data = {}) =>
    api.post(`/stores/${storeId}/orders/${orderId}/partial-refund/`, data);
export const getOrderCancelReasons = (storeId) =>
    api.get(`/stores/${storeId}/orders/cancel-reasons/`);

/** Download store orders as Excel (.xlsx). Optional: a status (e.g. paid) and the days, 'YYYY-MM-DD', both included. */
export const exportOrdersExcel = (storeId, storeName = '', { status, dateFrom, dateTo } = {}) => {
    const params = {};
    if (status && status !== 'all') params.status = status;
    if (dateFrom) params.date_from = dateFrom;
    if (dateTo) params.date_to = dateTo;
    const safe = String(storeName || storeId).replace(/[^\w.-]+/g, '_').slice(0, 40) || 'store';
    const suffix = status && status !== 'all' ? `_${status}` : '';
    return apiDownload(api, `/stores/${storeId}/orders/export/`, {
        params,
        fallbackFilename: `orders_${safe}${suffix}.xlsx`,
        mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    });
};

// --- Tickets / customer messages ---
export const getTickets = (storeId, { refresh = false } = {}) =>
    api.get(`/stores/${storeId}/tickets/`, { params: refresh ? { refresh: 1 } : {} });
export const createTestTicket = (storeId) => api.post(`/stores/${storeId}/tickets/test/`);
export const replyToTicket = (storeId, ticketId, data) =>
    api.post(`/stores/${storeId}/tickets/${ticketId}/reply/`, data);

/** Download store tickets as Excel (.xlsx). */
export const exportTicketsExcel = (storeId, storeName = '') => {
    const safe = String(storeName || storeId).replace(/[^\w.-]+/g, '_').slice(0, 40) || 'store';
    return apiDownload(api, `/stores/${storeId}/tickets/export/`, {
        fallbackFilename: `tickets_${safe}.xlsx`,
        mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    });
};
