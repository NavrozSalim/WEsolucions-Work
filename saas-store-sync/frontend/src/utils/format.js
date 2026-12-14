// One place for how numbers, dates and vendor names are shown, so every page matches.
// Dates use the Australian order (day/month/year); numbers get thousands separators.

const LOCALE = 'en-AU';

export function formatNumber(value) {
    const n = Number(value);
    if (value === null || value === undefined || value === '' || !Number.isFinite(n)) return '—';
    return n.toLocaleString(LOCALE);
}

function toDate(value) {
    if (!value) return null;
    const d = value instanceof Date ? value : new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
}

/** 14 Dec 2026 */
export function formatDate(value) {
    const d = toDate(value);
    return d ? d.toLocaleDateString(LOCALE, { day: 'numeric', month: 'short', year: 'numeric' }) : '—';
}

/** 14 Dec 2026, 4:01 pm */
export function formatDateTime(value) {
    const d = toDate(value);
    if (!d) return '—';
    return d.toLocaleString(LOCALE, {
        day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit',
    });
}

// Display names for vendor codes, so "EBAYAU", "EbayAU" and "eBay AU" all read the same.
const VENDOR_NAMES = {
    amazon_au: 'Amazon AU',
    amazonau: 'Amazon AU',
    ebay_au: 'eBay AU',
    ebayau: 'eBay AU',
    costco_au: 'Costco AU',
    costcoau: 'Costco AU',
    costway_au: 'Costway AU',
    costwayau: 'Costway AU',
    vevor_au: 'Vevor AU',
    vevorau: 'Vevor AU',
    v8: 'V8',
    wallkoala: 'Wallkoala',
};

export function vendorName(value) {
    const raw = String(value || '').trim();
    if (!raw) return '';
    const key = raw.toLowerCase().replace(/[\s-]+/g, '_');
    return VENDOR_NAMES[key] || VENDOR_NAMES[key.replace(/_/g, '')] || raw;
}
