import api from './api';
import { apiDownload } from '../utils/downloadFile';

/** The US buying laptops of the open store's owner, with the stores and purchase accounts each one buys with. */
export async function getBuyingLaptops(storeId) {
    const response = await api.get('/buying-laptop/', { params: { store: storeId } });
    return response.data;
}

const setupFile = (data) => apiDownload(api, '/buying-laptop/', {
    method: 'post', data, fallbackFilename: 'buying-laptop-setup.bat',
});

/** One more laptop for these stores (names): downloads its setup file. The other laptops keep working. */
export function addBuyingLaptop(storeId, name, stores) {
    return setupFile({ store: storeId, name, stores });
}

/** A new setup file for this laptop. The laptop that has the earlier one stops buying. */
export function downloadBuyingLaptopSetup(storeId, laptopId) {
    return setupFile({ store: storeId, laptop: laptopId });
}

/** The stores (names) this laptop buys for. A store that was on another laptop moves. */
export function setBuyingLaptopStores(storeId, laptopId, stores) {
    return api.patch('/buying-laptop/', { store: storeId, laptop: laptopId, stores });
}

export function removeBuyingLaptop(storeId, laptopId) {
    return api.delete('/buying-laptop/', { params: { store: storeId, laptop: laptopId } });
}
