import api from './api';
import { apiDownload } from '../utils/downloadFile';

/** The US buying laptop of the open store's owner, with the stores and purchase accounts it buys with. */
export async function getBuyingLaptop(storeId) {
    const response = await api.get('/buying-laptop/', { params: { store: storeId } });
    return response.data;
}

/** Downloads the one-click setup file. An earlier one-click buying laptop stops working. */
export function downloadBuyingLaptopSetup(storeId) {
    return apiDownload(api, '/buying-laptop/', {
        method: 'post',
        data: { store: storeId },
        fallbackFilename: 'US-buying-laptop-setup.bat',
    });
}

export function removeBuyingLaptop(storeId) {
    return api.delete('/buying-laptop/', { params: { store: storeId } });
}
