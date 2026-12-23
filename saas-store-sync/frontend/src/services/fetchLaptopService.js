import api from './api';
import { apiDownload } from '../utils/downloadFile';

/** US accounts (WMS, ZAK, ...) with their stores and the laptop that fetches their orders. */
export async function getFetchLaptops() {
    const response = await api.get('/fetch-laptops/');
    return response.data?.accounts || [];
}

/** Downloads the one-click setup file. An earlier laptop of the same account stops working. */
export function downloadLaptopSetup(account) {
    return apiDownload(api, '/fetch-laptops/', {
        method: 'post',
        data: { account },
        fallbackFilename: `${account}-fetch-laptop-setup.bat`,
    });
}

export function removeFetchLaptop(id) {
    return api.delete(`/fetch-laptops/${id}/`);
}
