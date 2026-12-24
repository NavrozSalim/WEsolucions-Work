import api from './api';
import { apiDownload } from '../utils/downloadFile';

export async function getAutoBotJobs() {
    const response = await api.get('/auto-bot/jobs/');
    return response.data;
}

export async function createAutoBotJob({ jobType, file, storeName }) {
    const body = new FormData();
    body.append('job_type', jobType);
    body.append('file', file);
    body.append('store_name', storeName || '');
    const response = await api.post('/auto-bot/jobs/', body);
    return response.data;
}

export async function cancelAutoBotJob(jobId) {
    const response = await api.post(`/auto-bot/jobs/${jobId}/cancel/`);
    return response.data;
}

export async function deleteAutoBotJob(jobId) {
    await api.delete(`/auto-bot/jobs/${jobId}/`);
}

/** Etsy restricted the shop and a person looked at it: its waiting jobs may start again. */
export async function continueAutoBotStore(jobId) {
    const response = await api.post(`/auto-bot/jobs/${jobId}/continue/`);
    return response.data;
}

/** The one-click setup file of an account's listing laptop. An earlier laptop of the account stops working. */
export function downloadListingLaptopSetup(account) {
    return apiDownload(api, '/auto-bot/laptops/setup/', {
        method: 'post',
        data: { account },
        fallbackFilename: `${account}-listing-laptop-setup.bat`,
    });
}

export function removeListingLaptop(id) {
    return api.delete(`/auto-bot/laptops/${id}/`);
}

export async function getAutoBotLaptops() {
    const response = await api.get('/auto-bot/laptops/');
    return response.data;
}

/** A sample .xlsx (header row plus one example row) for a job type. */
export function downloadAutoBotTemplate(jobType) {
    return apiDownload(api, `/auto-bot/templates/${jobType}/`, {
        fallbackFilename: `${jobType}-sample.xlsx`,
    });
}

/** kind is 'input', 'done' or 'remaining'. */
export function downloadAutoBotFile(jobId, kind) {
    return apiDownload(api, `/auto-bot/jobs/${jobId}/download/${kind}/`, {
        fallbackFilename: `${kind}.xlsx`,
    });
}


/** Catalog page: build a store's price and stock file for the bot. Nothing is queued yet. */
export async function prepareCatalogBotFile(storeId, { storeName, vendorId, scope, status, stock, search }) {
    const response = await api.post(`/stores/${storeId}/catalog/auto-bot/prepare/`, {
        store_name: storeName,
        vendor_id: vendorId || '',
        scope,
        status: status || '',
        stock: stock || '',
        search: search || '',
    });
    return response.data;
}

export function downloadCatalogBotFile(storeId, snapshot, fileName) {
    return apiDownload(api, `/stores/${storeId}/catalog/auto-bot/file/`, {
        params: { snapshot },
        fallbackFilename: fileName,
    });
}

/** Queue the prepared file for the laptops. */
export async function sendCatalogBotFile(storeId, snapshot) {
    const response = await api.post(`/stores/${storeId}/catalog/auto-bot/send/`, { snapshot });
    return response.data;
}
