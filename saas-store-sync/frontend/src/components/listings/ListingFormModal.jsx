import { useEffect, useMemo, useState } from 'react';
import { X } from 'lucide-react';
import Button from '../ui/Button';
import Input from '../ui/Input';
import Select from '../ui/Select';
import { createListing, downloadBunningsErrorReport, updateListing } from '../../services/listingService';
import { getStore } from '../../services/storeService';
import ListingPhotoUploader from './ListingPhotoUploader';
import { ReverbCategorySelect, ReverbConditionSelect } from './ReverbCatalogSelects';
import { BunningsAttributeFields, BunningsCategorySelect, BunningsLogisticSelect } from './BunningsCatalogSelects';
import BunningsErrorReport, { bunningsErrorsFromListing } from './BunningsErrorReport';

const EMPTY_LASOO = {
    action: 'create',
    vendor_name: '',
    vendor_url: '',
    vendor_id: '',
    marketplace_name: '',
    store_name: '',
    product_key: '',
    variant_key: '',
    title: '',
    description: '',
    brand: '',
    category: '',
    sku: '',
    barcode: '',
    option_1_name: '',
    option_1_value: '',
    option_2_name: '',
    option_2_value: '',
    option_3_name: '',
    option_3_value: '',
    option_4_name: '',
    option_4_value: '',
    variation_image_url: '',
    source_vendor_code: '',
    image_urls: '',
    inventory: '0',
    infinite_quantity: false,
    original_price: '',
    sale_price: '',
};

const EMPTY_SHOPIFY = {
    ...EMPTY_LASOO,
    inventory: '1',
    tags: '',
    publish_status: 'draft',
};

const EMPTY_REVERB = {
    action: 'create',
    vendor_name: '',
    vendor_url: '',
    vendor_id: '',
    marketplace_name: '',
    store_name: '',
    sku: '',
    title: '',
    make: '',
    model: '',
    description: '',
    finish: '',
    year: '',
    condition_uuid: '',
    category_uuid: '',
    sale_price: '',
    currency: 'USD',
    inventory: '1',
    barcode: '',
    upc_does_not_apply: false,
    source_vendor_code: '',
    image_urls: '',
    publish_status: 'draft',
    free_shipping: true,
};

const EMPTY_ETSY = {
    action: 'create',
    vendor_name: '',
    vendor_url: '',
    vendor_id: '',
    marketplace_name: '',
    store_name: '',
    sku: '',
    title: '',
    description: '',
    taxonomy_id: '',
    who_made: 'someone_else',
    when_made: '2020_2024',
    sale_price: '',
    inventory: '1',
    image_urls: '',
    shipping_profile_id: '',
    readiness_state_id: '',
    publish_status: 'draft',
    source_vendor_code: '',
};

function isNoraCode(code) {
    return /nora/i.test(String(code || ''));
}

function isVevorCode(code) {
    return /vevor/i.test(String(code || ''));
}

function isCostwayCode(code) {
    return /costway/i.test(String(code || ''));
}

function isWallkoalaCode(code) {
    return /wall\s*koala|wallkoala/i.test(String(code || ''));
}

function isV8Code(code) {
    return String(code || '').trim().toLowerCase().replace(/[\s_-]/g, '') === 'v8';
}

function isFeedVendorCode(code) {
    return isVevorCode(code) || isCostwayCode(code);
}

function vendorUrlPlaceholder(code) {
    const c = String(code || '').toLowerCase();
    if (c.includes('amazonau') || c.includes('amazon_au') || c.includes('amazon-au')) {
        return 'https://www.amazon.com.au/dp/…';
    }
    if (c.includes('amazon')) return 'https://www.amazon.com/dp/…';
    if (c.includes('ebayau') || c.includes('ebay_au') || c.includes('ebay-au')) {
        return 'https://www.ebay.com.au/itm/…';
    }
    if (c.includes('ebay')) return 'https://www.ebay.com/itm/…';
    if (c.includes('costco')) return 'https://www.costco.com.au/…';
    if (c.includes('costway')) return 'https://au.costway.com/…';
    if (c.includes('vevor')) return 'https://www.vevor.com.au/…';
    if (c.includes('wallkoala') || c.includes('wall koala') || isV8Code(c)) {
        return '(optional — not used for scrape)';
    }
    if (c.includes('heb')) return 'https://www.heb.com/…';
    return 'https://… (product page used for price & stock scrape)';
}

function VendorSourceFields({
    noraSelected,
    vevorSelected,
    costwaySelected,
    selectedVendor,
    form,
    set,
    urlRequired = false,
}) {
    const feedSelected = vevorSelected || costwaySelected;
    const wallkoalaSelected = isWallkoalaCode(selectedVendor);
    const v8Selected = isV8Code(selectedVendor);
    return (
        <>
            <div className="sm:col-span-2">
                <Input
                    label="Vendor URL (Optional)"
                    placeholder={vendorUrlPlaceholder(selectedVendor)}
                    value={form.vendor_url}
                    onChange={set('vendor_url')}
                    type="url"
                    required={!!urlRequired && !noraSelected && !feedSelected && !wallkoalaSelected && !v8Selected}
                />
                {noraSelected ? (
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                        Price is scraped from this link. Inventory comes from the Nora Excel file.
                    </p>
                ) : null}
                {wallkoalaSelected ? (
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                        Optional. Price and stock come from the Wallkoala file by Vendor ID (Vendor Price and Vendor Inventory). Vendor Shipping Price is not added.
                    </p>
                ) : null}
                {v8Selected ? (
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                        Optional. Stock and price come from the V8 file: the Vendor ID is matched to column A (SKU), stock is column B (Inventory), and the cost is the AU Price column. The selling price adds this store&apos;s margins.
                    </p>
                ) : null}
                {vevorSelected ? (
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                        Price and stock come from the Vevor feed by product ID (listing SKU or Vendor ID), not this page.
                    </p>
                ) : null}
                {costwaySelected ? (
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                        Price and stock come from the Costway AU CSV feed by SKU (listing SKU or Vendor ID), not this page.
                    </p>
                ) : null}
            </div>
            {(noraSelected || wallkoalaSelected || v8Selected || feedSelected) ? (
                <div className="sm:col-span-2">
                    <Input
                        label={v8Selected ? 'Vendor ID' : 'Vendor ID (Optional)'}
                        placeholder={
                            noraSelected
                                ? 'Nora BarCode after cleaning, e.g. 8FNZ100-DL-G1'
                                : v8Selected
                                    ? 'SKU from column A of the V8 file, e.g. C002-box'
                                : wallkoalaSelected
                                    ? 'Vendor ID from the Wallkoala file, e.g. WK-NEW-1001'
                                    : costwaySelected
                                        ? 'Costway SKU from the feed, if different from listing SKU'
                                        : 'Vevor SKU from the feed, if different from listing SKU'
                        }
                        value={form.vendor_id}
                        onChange={set('vendor_id')}
                        required={noraSelected || wallkoalaSelected || v8Selected}
                    />
                </div>
            ) : null}
        </>
    );
}

function Textarea({ label, rows = 3, ...props }) {
    return (
        <div>
            {label && (
                <label className="block text-sm font-medium text-slate-700 dark:text-slate-300 mb-1">{label}</label>
            )}
            <textarea
                rows={rows}
                className="block w-full rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 shadow-xs focus:border-accent-500 focus:ring-1 focus:ring-accent-500 px-3 py-2 text-sm outline-hidden"
                {...props}
            />
        </div>
    );
}

const EMPTY_MYDEAL = {
    action: 'create',
    vendor_name: '',
    vendor_url: '',
    vendor_id: '',
    marketplace_name: '',
    store_name: '',
    sku: '',
    product_key: '',
    variant_key: '',
    title: '',
    description: '',
    brand: '',
    tags: '',
    specifications: '',
    condition: 'New',
    category: '',
    gtin: '',
    mpn: '',
    image_urls: '',
    inventory: '1',
    infinite_quantity: false,
    sale_price: '',
    original_price: '',
    weight: '',
    weight_unit: 'kg',
    length: '',
    height: '',
    width: '',
    dimension_unit: 'cm',
    shipping_cost_category: 'Flat',
    shipping_cost_standard: '0',
    custom_freight_scheme_id: '',
    is_direct_import: false,
    max_days_for_delivery: '10',
    delivery_time: '5-10 business days',
    has_48_hours_dispatch: false,
    option_1_name: '',
    option_1_value: '',
    option_2_name: '',
    option_2_value: '',
    option_3_name: '',
    option_3_value: '',
    source_vendor_code: '',
};

const EMPTY_TEMU = {
    action: 'create',
    vendor_name: '',
    vendor_url: '',
    vendor_id: '',
    marketplace_name: '',
    store_name: '',
    sku: '',
    product_key: '',
    variant_key: '',
    title: '',
    description: '',
    brand: '',
    category: '',
    warehouse_id: '',
    shipping_template_id: '',
    image_urls: '',
    variation_image_url: '',
    inventory: '1',
    infinite_quantity: false,
    sale_price: '',
    original_price: '',
    currency: 'AUD',
    barcode: '',
    weight: '',
    weight_unit: 'kg',
    length: '',
    width: '',
    height: '',
    dimension_unit: 'cm',
    option_1_name: '',
    option_1_value: '',
    option_2_name: '',
    option_2_value: '',
    option_3_name: '',
    option_3_value: '',
    publish_status: 'draft',
    source_vendor_code: '',
};

const EMPTY_BUNNINGS = {
    action: 'create',
    vendor_name: '',
    vendor_url: '',
    vendor_id: '',
    marketplace_name: '',
    store_name: '',
    sku: '',
    title: '',
    description: '',
    brand: '',
    category: '',
    gtin: '',
    mpn: '',
    image_urls: '',
    inventory: '1',
    infinite_quantity: false,
    sale_price: '',
    original_price: '',
    logistic_class: '',
    leadtime_to_ship: '2',
    weight: '',
    weight_unit: 'kg',
    length: '',
    height: '',
    width: '',
    dimension_unit: 'cm',
    product_key: '',
    variant_key: '',
    option_1_name: '',
    option_1_value: '',
    option_2_name: '',
    option_2_value: '',
    option_3_name: '',
    option_3_value: '',
    option_4_name: '',
    option_4_value: '',
    variation_image_url: '',
    source_vendor_code: '',
    attributes: {},
};

/**
 * Create or edit a single managed-store listing ("created product").
 * Field order matches the bulk listing CSV template for Reverb / Lasoo / MyDeal / Bunnings / Temu.
 */
export default function ListingFormModal({
    open,
    onClose,
    onSaved,
    storeId,
    listing = null,
    marketplaceCode = '',
}) {
    const isEdit = !!listing;
    const code = String(marketplaceCode || '').trim().toLowerCase();
    const isReverb = code === 'reverb';
    const isMydeal = code === 'mydeal';
    const isEtsy = code === 'etsy';
    const isLasoo = code === 'lasoo';
    const isBunnings = code === 'bunnings';
    const isTemu = code === 'temu';
    const isShopify = code === 'shopify';
    const willPushLasoo = Boolean(
        isLasoo
        && isEdit
        && (
            String(listing?.status || '').startsWith('uploaded')
            || listing?.last_uploaded_at
        )
    );
    const emptyForm = isReverb
        ? EMPTY_REVERB
        : isMydeal
          ? EMPTY_MYDEAL
          : isEtsy
            ? EMPTY_ETSY
            : isBunnings
              ? EMPTY_BUNNINGS
              : isTemu
                ? EMPTY_TEMU
                : isShopify
                  ? EMPTY_SHOPIFY
                  : EMPTY_LASOO;
    const [form, setForm] = useState(emptyForm);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState('');
    const [storeVendors, setStoreVendors] = useState([]);
    const [storeMeta, setStoreMeta] = useState({ name: '', marketplace_name: '' });

    useEffect(() => {
        if (!open || !storeId) return;
        let cancelled = false;
        getStore(storeId)
            .then((res) => {
                if (cancelled) return;
                const data = res.data || {};
                setStoreMeta({
                    name: data.name || '',
                    marketplace_name: data.marketplace_name || '',
                });
                const settings = data.vendor_price_settings || [];
                const opts = settings
                    .filter((vp) => vp.vendor_code || vp.vendor)
                    .map((vp) => ({
                        code: String(vp.vendor_code || '').trim().toLowerCase(),
                        name: vp.vendor_name || vp.vendor_code || 'Vendor',
                    }))
                    .filter((v) => v.code);
                setStoreVendors(opts);
            })
            .catch(() => {
                if (!cancelled) {
                    setStoreVendors([]);
                    setStoreMeta({ name: '', marketplace_name: '' });
                }
            });
        return () => {
            cancelled = true;
        };
    }, [open, storeId]);

    useEffect(() => {
        if (!open) return;
        setError('');
        const defaults = {
            marketplace_name: storeMeta.marketplace_name || '',
            store_name: storeMeta.name || '',
        };
        if (listing) {
            if (isReverb) {
                setForm({
                    ...EMPTY_REVERB,
                    ...defaults,
                    action: listing.action || 'create',
                    sku: listing.sku || '',
                    title: listing.title || '',
                    make: listing.make || listing.brand || '',
                    model: listing.model || '',
                    description: listing.description || '',
                    finish: listing.finish || '',
                    year: listing.year || '',
                    condition_uuid: listing.condition_uuid || '',
                    category_uuid: listing.category_uuid || listing.category || '',
                    sale_price: String(listing.sale_price ?? listing.original_price ?? ''),
                    currency: listing.currency || 'USD',
                    inventory: String(listing.inventory ?? 1),
                    barcode: listing.barcode || '',
                    upc_does_not_apply: listing.barcode
                        ? false
                        : !!listing.upc_does_not_apply,
                    source_vendor_code: listing.source_vendor_code || '',
                    vendor_name: listing.vendor_name || '',
                    vendor_url: listing.vendor_url || '',
                    vendor_id: listing.vendor_id || '',
                    image_urls: listing.image_urls || '',
                    publish_status: listing.publish_status === 'live' ? 'live' : 'draft',
                    free_shipping: listing.free_shipping !== false,
                    marketplace_name: listing.marketplace_name || defaults.marketplace_name,
                    store_name: listing.store_name || defaults.store_name,
                });
            } else if (isMydeal) {
                setForm({
                    ...EMPTY_MYDEAL,
                    ...defaults,
                    action: listing.action || 'create',
                    sku: listing.sku || '',
                    product_key: listing.external_product_key || listing.product_key || '',
                    variant_key: listing.external_variant_key || listing.variant_key || '',
                    title: listing.title || '',
                    description: listing.description || '',
                    brand: listing.brand || '',
                    tags: listing.tags || '',
                    specifications: listing.specifications || '',
                    condition: listing.condition || 'New',
                    category: listing.category || '',
                    gtin: listing.gtin || listing.barcode || '',
                    mpn: listing.mpn || '',
                    image_urls: listing.image_urls || '',
                    inventory: String(listing.inventory ?? 1),
                    infinite_quantity: !!listing.infinite_quantity,
                    sale_price: String(listing.sale_price ?? ''),
                    original_price: String(listing.original_price ?? ''),
                    weight: listing.weight || '',
                    weight_unit: listing.weight_unit || 'kg',
                    length: listing.length || '',
                    height: listing.height || '',
                    width: listing.width || '',
                    dimension_unit: listing.dimension_unit || 'cm',
                    shipping_cost_category: listing.shipping_cost_category || 'Flat',
                    shipping_cost_standard: String(listing.shipping_cost_standard ?? '0'),
                    custom_freight_scheme_id: listing.custom_freight_scheme_id || '',
                    is_direct_import: !!listing.is_direct_import,
                    max_days_for_delivery: String(listing.max_days_for_delivery || '10'),
                    delivery_time: listing.delivery_time || '5-10 business days',
                    has_48_hours_dispatch: !!listing.has_48_hours_dispatch,
                    option_1_name: listing.option_1_name || '',
                    option_1_value: listing.option_1_value || '',
                    option_2_name: listing.option_2_name || '',
                    option_2_value: listing.option_2_value || '',
                    option_3_name: listing.option_3_name || '',
                    option_3_value: listing.option_3_value || '',
                    source_vendor_code: listing.source_vendor_code || '',
                    vendor_name: listing.vendor_name || '',
                    vendor_url: listing.vendor_url || '',
                    vendor_id: listing.vendor_id || '',
                    marketplace_name: listing.marketplace_name || defaults.marketplace_name,
                    store_name: listing.store_name || defaults.store_name,
                });
            } else if (isBunnings) {
                setForm({
                    ...EMPTY_BUNNINGS,
                    ...defaults,
                    action: listing.action || 'create',
                    sku: listing.sku || '',
                    title: listing.title || '',
                    description: listing.description || '',
                    brand: listing.brand || '',
                    category: listing.category || '',
                    gtin: listing.gtin || listing.barcode || '',
                    mpn: listing.mpn || '',
                    image_urls: listing.image_urls || '',
                    inventory: String(listing.inventory ?? 1),
                    infinite_quantity: !!listing.infinite_quantity,
                    sale_price: String(listing.sale_price ?? ''),
                    original_price: String(listing.original_price ?? ''),
                    logistic_class: listing.logistic_class || '',
                    leadtime_to_ship: String(listing.leadtime_to_ship || '2'),
                    weight: listing.weight || '',
                    weight_unit: listing.weight_unit || 'kg',
                    length: listing.length || '',
                    height: listing.height || '',
                    width: listing.width || '',
                    dimension_unit: listing.dimension_unit || 'cm',
                    product_key: listing.external_product_key || listing.product_key || '',
                    variant_key: listing.external_variant_key || listing.variant_key || '',
                    option_1_name: listing.option_1_name || '',
                    option_1_value: listing.option_1_value || '',
                    option_2_name: listing.option_2_name || '',
                    option_2_value: listing.option_2_value || '',
                    option_3_name: listing.option_3_name || '',
                    option_3_value: listing.option_3_value || '',
                    option_4_name: listing.option_4_name || '',
                    option_4_value: listing.option_4_value || '',
                    variation_image_url: listing.variation_image_url || '',
                    source_vendor_code: listing.source_vendor_code || '',
                    vendor_name: listing.vendor_name || '',
                    vendor_url: listing.vendor_url || '',
                    vendor_id: listing.vendor_id || '',
                    marketplace_name: listing.marketplace_name || defaults.marketplace_name,
                    store_name: listing.store_name || defaults.store_name,
                    attributes:
                        listing.attributes && typeof listing.attributes === 'object'
                            ? listing.attributes
                            : {},
                });
            } else if (isTemu) {
                setForm({
                    ...EMPTY_TEMU,
                    ...defaults,
                    action: listing.action || 'create',
                    sku: listing.sku || '',
                    product_key: listing.external_product_key || listing.product_key || '',
                    variant_key: listing.external_variant_key || listing.variant_key || '',
                    title: listing.title || '',
                    description: listing.description || '',
                    brand: listing.brand || '',
                    category: listing.category || '',
                    warehouse_id: listing.warehouse_id || '',
                    shipping_template_id: listing.shipping_template_id || '',
                    image_urls: listing.image_urls || '',
                    variation_image_url: listing.variation_image_url || '',
                    inventory: String(listing.inventory ?? 1),
                    infinite_quantity: !!listing.infinite_quantity,
                    sale_price: String(listing.sale_price ?? ''),
                    original_price: String(listing.original_price ?? ''),
                    currency: listing.currency || 'AUD',
                    barcode: listing.barcode || '',
                    weight: listing.weight || '',
                    weight_unit: listing.weight_unit || 'kg',
                    length: listing.length || '',
                    width: listing.width || '',
                    height: listing.height || '',
                    dimension_unit: listing.dimension_unit || 'cm',
                    option_1_name: listing.option_1_name || '',
                    option_1_value: listing.option_1_value || '',
                    option_2_name: listing.option_2_name || '',
                    option_2_value: listing.option_2_value || '',
                    option_3_name: listing.option_3_name || '',
                    option_3_value: listing.option_3_value || '',
                    publish_status: listing.publish_status === 'live' ? 'live' : 'draft',
                    source_vendor_code: listing.source_vendor_code || '',
                    vendor_name: listing.vendor_name || '',
                    vendor_url: listing.vendor_url || '',
                    vendor_id: listing.vendor_id || '',
                    marketplace_name: listing.marketplace_name || defaults.marketplace_name,
                    store_name: listing.store_name || defaults.store_name,
                });
            } else if (isEtsy) {
                setForm({
                    ...EMPTY_ETSY,
                    ...defaults,
                    action: listing.action || 'create',
                    sku: listing.sku || '',
                    title: listing.title || '',
                    description: listing.description || '',
                    taxonomy_id: listing.taxonomy_id || listing.category || '',
                    who_made: listing.who_made || 'someone_else',
                    when_made: listing.when_made || '2020_2024',
                    sale_price: String(listing.sale_price ?? listing.original_price ?? ''),
                    inventory: String(listing.inventory ?? 1),
                    image_urls: listing.image_urls || '',
                    shipping_profile_id: listing.shipping_profile_id || '',
                    readiness_state_id: listing.readiness_state_id || '',
                    publish_status: listing.publish_status === 'live' ? 'live' : 'draft',
                    source_vendor_code: listing.source_vendor_code || '',
                    vendor_name: listing.vendor_name || '',
                    vendor_url: listing.vendor_url || '',
                    vendor_id: listing.vendor_id || '',
                    marketplace_name: listing.marketplace_name || defaults.marketplace_name,
                    store_name: listing.store_name || defaults.store_name,
                });
            } else {
                setForm({
                    ...EMPTY_LASOO,
                    ...defaults,
                    action: listing.action || 'create',
                    product_key: listing.external_product_key || '',
                    variant_key: listing.external_variant_key || '',
                    title: listing.title || '',
                    description: listing.description || '',
                    brand: listing.brand || '',
                    category: listing.category || '',
                    sku: listing.sku || '',
                    barcode: listing.barcode || '',
                    option_1_name: listing.option_1_name || '',
                    option_1_value: listing.option_1_value || '',
                    option_2_name: listing.option_2_name || '',
                    option_2_value: listing.option_2_value || '',
                    option_3_name: listing.option_3_name || '',
                    option_3_value: listing.option_3_value || '',
                    option_4_name: listing.option_4_name || '',
                    option_4_value: listing.option_4_value || '',
                    variation_image_url: listing.variation_image_url || '',
                    source_vendor_code: listing.source_vendor_code || '',
                    vendor_name: listing.vendor_name || '',
                    vendor_url: listing.vendor_url || '',
                    vendor_id: listing.vendor_id || '',
                    image_urls: listing.image_urls || '',
                    inventory: String(listing.inventory ?? 0),
                    infinite_quantity: !!listing.infinite_quantity,
                    original_price: String(listing.original_price ?? ''),
                    sale_price: String(listing.sale_price ?? ''),
                    marketplace_name: listing.marketplace_name || defaults.marketplace_name,
                    store_name: listing.store_name || defaults.store_name,
                    ...(isShopify
                        ? {
                            tags: listing.tags || '',
                            publish_status: listing.publish_status === 'live' ? 'live' : 'draft',
                            option_4_name: '',
                            option_4_value: '',
                        }
                        : {}),
                });
            }
        } else {
            setForm({
                ...(isReverb
                    ? EMPTY_REVERB
                    : isMydeal
                      ? EMPTY_MYDEAL
                      : isEtsy
                        ? EMPTY_ETSY
                        : isBunnings
                          ? EMPTY_BUNNINGS
                          : isTemu
                            ? EMPTY_TEMU
                            : isShopify
                              ? EMPTY_SHOPIFY
                              : EMPTY_LASOO),
                ...defaults,
            });
        }
    }, [open, listing, isReverb, isMydeal, isEtsy, isBunnings, isTemu, isShopify, storeMeta.name, storeMeta.marketplace_name]);

    const vendorOptions = useMemo(() => {
        const opts = [{ value: '', label: storeVendors.length ? 'Select vendor…' : 'No vendors on store Price settings' }];
        storeVendors.forEach((v) => {
            opts.push({ value: v.code, label: v.name });
        });
        return opts;
    }, [storeVendors]);

    const selectedVendor = form.source_vendor_code || '';
    const noraSelected = isNoraCode(selectedVendor);
    const vevorSelected = isVevorCode(selectedVendor);
    const costwaySelected = isCostwayCode(selectedVendor);
    const wallkoalaSelected = isWallkoalaCode(selectedVendor);
    const v8Selected = isV8Code(selectedVendor);
    const selectedVendorName =
        storeVendors.find((v) => v.code === selectedVendor)?.name || form.vendor_name || '';

    if (!open) return null;

    const set = (field) => (e) => {
        const value = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
        setForm((f) => ({ ...f, [field]: value }));
    };

    const setVendor = (e) => {
        const code = e.target.value;
        const name = storeVendors.find((v) => v.code === code)?.name || '';
        const keepVendorId = isNoraCode(code) || isFeedVendorCode(code) || isWallkoalaCode(code) || isV8Code(code);
        setForm((f) => ({
            ...f,
            source_vendor_code: code,
            vendor_name: name,
            ...(keepVendorId
                ? { vendor_url: f.vendor_url }
                : {
                    vendor_id: (isNoraCode(f.source_vendor_code) || isFeedVendorCode(f.source_vendor_code) || isWallkoalaCode(f.source_vendor_code) || isV8Code(f.source_vendor_code))
                        ? ''
                        : f.vendor_id,
                }),
        }));
    };

    const handleSubmit = (e) => {
        e.preventDefault();
        setSaving(true);
        setError('');
        const photoCount = String(form.image_urls || '')
            .split(/[|;\n,]+/)
            .map((s) => s.trim())
            .filter(Boolean).length;
        if (photoCount === 0) {
            setError('Add at least one photo (upload or paste Photo URLs).');
            setSaving(false);
            return;
        }
        if (storeVendors.length > 0 && !String(form.source_vendor_code || '').trim()) {
            setError('Select a Vendor Name from this store’s Price settings.');
            setSaving(false);
            return;
        }
        if (noraSelected && !String(form.vendor_id || '').trim()) {
            setError('Vendor ID is required for Nora Inventory.');
            setSaving(false);
            return;
        }
        if (wallkoalaSelected && !String(form.vendor_id || '').trim()) {
            setError('Vendor ID is required for Wallkoala (SKU from Excel).');
            setSaving(false);
            return;
        }
        if (v8Selected && !String(form.vendor_id || '').trim()) {
            setError('Vendor ID is required for V8 (SKU from column A of the V8 file).');
            setSaving(false);
            return;
        }
        if (selectedVendor && !noraSelected && !wallkoalaSelected && !v8Selected && !String(form.vendor_url || '').trim()) {
            setError('Vendor URL is required for the selected vendor.');
            setSaving(false);
            return;
        }
        let payload;
        if (isReverb) {
            const price = form.sale_price === '' ? 0 : form.sale_price;
            payload = {
                action: form.action,
                vendor_name: selectedVendorName || form.vendor_name || '',
                vendor_url: form.vendor_url,
                vendor_id: form.vendor_id || '',
                marketplace_name: form.marketplace_name || '',
                store_name: form.store_name || '',
                sku: form.sku,
                title: form.title,
                make: form.make,
                brand: form.make,
                model: form.model,
                description: form.description,
                finish: form.finish,
                year: form.year,
                condition_uuid: form.condition_uuid,
                condition: form.condition_uuid,
                category_uuid: form.category_uuid,
                category: form.category_uuid,
                sale_price: price,
                original_price: price,
                currency: form.currency || 'USD',
                inventory: parseInt(form.inventory, 10) || 0,
                barcode: form.barcode,
                upc_does_not_apply: String(form.barcode || '').trim()
                    ? false
                    : !!form.upc_does_not_apply,
                source_vendor_code: form.source_vendor_code || '',
                image_urls: form.image_urls,
                publish_status: form.publish_status === 'live' ? 'live' : 'draft',
                free_shipping: form.free_shipping !== false,
            };
        } else if (isEtsy) {
            const price = form.sale_price === '' ? 0 : form.sale_price;
            payload = {
                action: form.action,
                vendor_name: selectedVendorName || form.vendor_name || '',
                vendor_url: form.vendor_url,
                vendor_id: form.vendor_id || '',
                marketplace_name: form.marketplace_name || '',
                store_name: form.store_name || '',
                sku: form.sku,
                title: form.title,
                description: form.description,
                taxonomy_id: form.taxonomy_id,
                category: form.taxonomy_id,
                who_made: form.who_made || 'someone_else',
                when_made: form.when_made || '2020_2024',
                sale_price: price,
                original_price: price,
                inventory: parseInt(form.inventory, 10) || 0,
                image_urls: form.image_urls,
                shipping_profile_id: form.shipping_profile_id || '',
                readiness_state_id: form.readiness_state_id || '',
                publish_status: form.publish_status === 'live' ? 'live' : 'draft',
                source_vendor_code: form.source_vendor_code || '',
            };
        } else if (isMydeal) {
            payload = {
                ...form,
                vendor_name: selectedVendorName || form.vendor_name || '',
                source_vendor_code: form.source_vendor_code || '',
                inventory: parseInt(form.inventory, 10) || 0,
                original_price: form.original_price === '' ? 0 : form.original_price,
                sale_price: form.sale_price === '' ? 0 : form.sale_price,
                barcode: form.gtin || form.barcode || '',
                gtin: form.gtin || '',
                is_direct_import: !!form.is_direct_import,
                has_48_hours_dispatch: !!form.has_48_hours_dispatch,
                infinite_quantity: !!form.infinite_quantity,
            };
        } else if (isBunnings) {
            payload = {
                ...form,
                vendor_name: selectedVendorName || form.vendor_name || '',
                source_vendor_code: form.source_vendor_code || '',
                inventory: parseInt(form.inventory, 10) || 0,
                original_price: form.original_price === '' ? 0 : form.original_price,
                sale_price: form.sale_price === '' ? 0 : form.sale_price,
                barcode: form.gtin || form.barcode || '',
                gtin: form.gtin || '',
                infinite_quantity: !!form.infinite_quantity,
                logistic_class: form.logistic_class || '',
                leadtime_to_ship: form.leadtime_to_ship || '2',
                category: form.category || '',
                attributes: form.attributes && typeof form.attributes === 'object' ? form.attributes : {},
            };
        } else if (isTemu) {
            const price = form.sale_price === '' ? 0 : form.sale_price;
            payload = {
                ...form,
                vendor_name: selectedVendorName || form.vendor_name || '',
                source_vendor_code: form.source_vendor_code || '',
                inventory: parseInt(form.inventory, 10) || 0,
                sale_price: price,
                original_price: form.original_price === '' ? price : form.original_price,
                category: form.category || '',
                cat_id: form.category || '',
                warehouse_id: form.warehouse_id || '',
                shipping_template_id: form.shipping_template_id || '',
                currency: form.currency || 'AUD',
                infinite_quantity: !!form.infinite_quantity,
                publish_status: form.publish_status === 'live' ? 'live' : 'draft',
            };
        } else if (isShopify) {
            payload = {
                ...form,
                vendor_name: selectedVendorName || form.vendor_name || '',
                source_vendor_code: form.source_vendor_code || '',
                inventory: parseInt(form.inventory, 10) || 0,
                // Blank Original Price means no compare-at price on Shopify.
                original_price: form.original_price === '' ? '' : form.original_price,
                sale_price: form.sale_price === '' ? 0 : form.sale_price,
                option_4_name: '',
                option_4_value: '',
                tags: form.tags || '',
                publish_status: form.publish_status === 'live' ? 'live' : 'draft',
            };
        } else {
            payload = {
                ...form,
                vendor_name: selectedVendorName || form.vendor_name || '',
                source_vendor_code: form.source_vendor_code || '',
                inventory: parseInt(form.inventory, 10) || 0,
                original_price: form.original_price === '' ? 0 : form.original_price,
                sale_price: form.sale_price === '' ? 0 : form.sale_price,
            };
        }
        if (!isReverb && !isEtsy) {
            const parent = String(payload.product_key || '').trim();
            const sku = String(payload.sku || '').trim();
            if (!sku && !parent) {
                setError('Parent SKU or SKU is required.');
                setSaving(false);
                return;
            }
            payload.sku = sku || parent;
            payload.variant_key = payload.sku;
            payload.product_key = parent || payload.sku;
        }
        const req = isEdit
            ? updateListing(storeId, listing.id, payload)
            : createListing(storeId, payload);
        req
            .then((res) => {
                onSaved?.(res.data);
                onClose();
            })
            .catch((err) => {
                const d = err.response?.data;
                let msg = d?.detail;
                if (Array.isArray(msg)) msg = msg.filter(Boolean).join(' ');
                if (msg && typeof msg !== 'string') msg = String(msg);
                if (!msg && d && typeof d === 'object') {
                    msg = Object.entries(d)
                        .flatMap(([k, v]) => (Array.isArray(v) ? v : [v]).map((x) => `${k}: ${x}`))
                        .join('. ');
                }
                setError(msg || 'Failed to save listing');
            })
            .finally(() => setSaving(false));
    };

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/50 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div
                className="relative flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl"
                onClick={(e) => e.stopPropagation()}
            >
                <div className="flex shrink-0 items-center justify-between border-b border-slate-200 dark:border-slate-700 px-6 py-4">
                    <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
                        {isEdit
                            ? `Edit listing — ${listing.sku || listing.external_variant_key}`
                            : isReverb
                              ? 'Create Reverb listing'
                              : isEtsy
                                ? 'Create Etsy listing'
                              : isMydeal
                                ? 'Create MyDeal listing'
                                : isBunnings
                                  ? 'Create Bunnings listing'
                                : isTemu
                                  ? 'Create Temu listing'
                                : isShopify
                                  ? 'Create Shopify listing'
                                : 'Create listing'}
                    </h2>
                    <button type="button" className="rounded-md p-2 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={onClose}>
                        <X className="h-5 w-5" />
                    </button>
                </div>

                <form onSubmit={handleSubmit} className="flex min-h-0 flex-1 flex-col">
                    <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
                        {error && (
                            <div className="mb-4 rounded-lg border border-rose-200 dark:border-rose-800 bg-rose-50 dark:bg-rose-900/20 px-4 py-3 text-sm text-rose-700 dark:text-rose-300">
                                {error}
                            </div>
                        )}
                        <p className="mb-4 text-xs text-slate-500 dark:text-slate-400">
                            Fields match the bulk listing template. Marketplace Name / Store Name can route to another of your stores (same as CSV).
                            {willPushLasoo
                                ? ' Saving pushes to Lasoo Connect only if this SKU already exists in seller inventory. A live lasoo.com.au page with a different SKU will not change.'
                                : ''}
                        </p>
                        {isEdit && (() => {
                            const bunningsErrors = isBunnings ? bunningsErrorsFromListing(listing) : [];
                            if (bunningsErrors.length) {
                                return (
                                    <div className="mb-4">
                                        <BunningsErrorReport
                                            errors={bunningsErrors}
                                            heading={listing?.marketplace_response_json?.catalog_status === 'invalid'
                                                ? 'Invalid data on Bunnings'
                                                : 'Not created on Bunnings'}
                                            onDownload={() => {
                                                downloadBunningsErrorReport(storeId, listing.id).catch((err) => {
                                                    setError(err.message || 'Could not download the Bunnings error report.');
                                                });
                                            }}
                                        />
                                    </div>
                                );
                            }
                            const errs = Array.isArray(listing?.validation_errors_json)
                                ? listing.validation_errors_json.filter((x) => typeof x === 'string' && x.trim())
                                : [];
                            const respErr = listing?.marketplace_response_json?.error;
                            const text = errs.length
                                ? errs.join(' ')
                                : (typeof respErr === 'string' ? respErr : '');
                            if (!text) return null;
                            return (
                            <div className="mb-4 rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 px-4 py-3 text-xs text-amber-700 dark:text-amber-300">
                                {text}
                            </div>
                            );
                        })()}

                        {isReverb ? (
                            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                                <div className="sm:col-span-2">
                                    <Select
                                        label="Vendor Name (Optional)"
                                        value={form.source_vendor_code || ''}
                                        onChange={setVendor}
                                        options={vendorOptions}
                                        required={storeVendors.length > 0}
                                    />
                                    {storeVendors.length === 0 && (
                                        <p className="mt-1 text-xs text-amber-600 dark:text-amber-400">
                                            Add vendors under Edit Store → Price, then create listings for scrape routing.
                                        </p>
                                    )}
                                </div>
                                <VendorSourceFields
                                    noraSelected={noraSelected}
                                    vevorSelected={vevorSelected}
                                    costwaySelected={costwaySelected}
                                    selectedVendor={selectedVendor}
                                    form={form}
                                    set={set}
                                    urlRequired={!!selectedVendor}
                                />
                                <Input
                                    label="Marketplace Name (Optional)"
                                    value={form.marketplace_name}
                                    onChange={set('marketplace_name')}
                                    placeholder="e.g. Reverb"
                                />
                                <Input
                                    label="Store Name (Optional)"
                                    value={form.store_name}
                                    onChange={set('store_name')}
                                    placeholder="Defaults to this store"
                                />
                                {!isEdit && (
                                    <Select
                                        label="Action"
                                        value={form.action}
                                        onChange={set('action')}
                                        options={[
                                            { value: 'create', label: 'Create — new listing' },
                                            { value: 'mapped', label: 'Mapped — already on the store' },
                                        ]}
                                    />
                                )}
                                <Input label="SKU" value={form.sku} onChange={set('sku')} required />
                                <div className="sm:col-span-2">
                                    <Input label="Title" value={form.title} onChange={set('title')} required />
                                </div>
                                <Input label="Make" value={form.make} onChange={set('make')} required />
                                <Input label="Model" value={form.model} onChange={set('model')} required />
                                <div className="sm:col-span-2">
                                    <Textarea
                                        label="Description"
                                        rows={10}
                                        value={form.description}
                                        onChange={set('description')}
                                        required
                                        placeholder={'Write like a Reverb listing.\n\nUse a blank line between paragraphs.\n\nFeature Title----Detail on each line for a bullet list.\nOr start lines with - for bullets.'}
                                    />
                                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                                        Tip: blank line = new paragraph. Lines like{' '}
                                        <span className="font-medium">Feature----detail</span> or starting with{' '}
                                        <span className="font-medium">-</span> become a bullet list on Reverb.
                                    </p>
                                </div>
                                <Input label="Finish (Optional)" value={form.finish} onChange={set('finish')} />
                                <Input label="Year (Optional)" value={form.year} onChange={set('year')} />
                                <ReverbConditionSelect
                                    storeId={storeId}
                                    value={form.condition_uuid}
                                    onChange={(uuid) => setForm((f) => ({ ...f, condition_uuid: uuid }))}
                                    required
                                />
                                <ReverbCategorySelect
                                    storeId={storeId}
                                    value={form.category_uuid}
                                    onChange={(uuid) => setForm((f) => ({ ...f, category_uuid: uuid }))}
                                    required
                                />
                                <Input
                                    label="Price"
                                    type="number"
                                    min="0"
                                    step="0.01"
                                    value={form.sale_price}
                                    onChange={set('sale_price')}
                                    required
                                />
                                <Input label="Currency (Optional)" value={form.currency} onChange={set('currency')} />
                                <Input
                                    label="Inventory"
                                    type="number"
                                    min="0"
                                    step="1"
                                    value={form.inventory}
                                    onChange={set('inventory')}
                                    required
                                />
                                <Input
                                    label="UPC (Optional)"
                                    value={form.barcode}
                                    onChange={(e) => {
                                        const barcode = e.target.value;
                                        setForm((f) => ({
                                            ...f,
                                            barcode,
                                            upc_does_not_apply: barcode.trim()
                                                ? false
                                                : f.upc_does_not_apply,
                                        }));
                                    }}
                                />
                                <label className="mt-6 flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300 sm:col-span-2">
                                    <input
                                        type="checkbox"
                                        className="h-4 w-4 rounded border-slate-300"
                                        checked={!!form.upc_does_not_apply && !String(form.barcode || '').trim()}
                                        disabled={!!String(form.barcode || '').trim()}
                                        onChange={set('upc_does_not_apply')}
                                    />
                                    UPC Does Not Apply (Optional)
                                </label>
                                <ListingPhotoUploader
                                    storeId={storeId}
                                    value={form.image_urls}
                                    onChange={(urls) => setForm((f) => ({ ...f, image_urls: urls }))}
                                    required
                                    label="Photo URLs"
                                />
                                <Select
                                    label="status (Optional)"
                                    value={form.publish_status}
                                    onChange={set('publish_status')}
                                    options={[
                                        { value: 'draft', label: 'draft — save unpublished' },
                                        { value: 'live', label: 'live — publish immediately' },
                                    ]}
                                />
                                <label className="mt-6 flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300">
                                    <input
                                        type="checkbox"
                                        className="h-4 w-4 rounded border-slate-300"
                                        checked={form.free_shipping !== false}
                                        onChange={set('free_shipping')}
                                    />
                                    free_shipping (Optional)
                                </label>
                            </div>
                        ) : isEtsy ? (
                            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                                <div className="sm:col-span-2">
                                    <Select
                                        label="Vendor Name (Optional)"
                                        value={form.source_vendor_code || ''}
                                        onChange={setVendor}
                                        options={vendorOptions}
                                        required={storeVendors.length > 0}
                                    />
                                </div>
                                <VendorSourceFields
                                    noraSelected={noraSelected}
                                    vevorSelected={vevorSelected}
                                    costwaySelected={costwaySelected}
                                    selectedVendor={selectedVendor}
                                    form={form}
                                    set={set}
                                    urlRequired={!!selectedVendor}
                                />
                                <Input label="SKU" value={form.sku} onChange={set('sku')} required />
                                <Input label="Price" type="number" step="0.01" min="0" value={form.sale_price} onChange={set('sale_price')} required />
                                <div className="sm:col-span-2">
                                    <Input label="Title" value={form.title} onChange={set('title')} required maxLength={140} />
                                </div>
                                <div className="sm:col-span-2">
                                    <Textarea label="Description" rows={5} value={form.description} onChange={set('description')} required />
                                </div>
                                <Input label="Taxonomy ID" value={form.taxonomy_id} onChange={set('taxonomy_id')} required placeholder="Etsy numeric taxonomy_id" />
                                <Input label="Inventory" type="number" min="0" value={form.inventory} onChange={set('inventory')} required />
                                <Select
                                    label="Who Made"
                                    value={form.who_made || 'someone_else'}
                                    onChange={set('who_made')}
                                    options={[
                                        { value: 'i_did', label: 'i_did' },
                                        { value: 'someone_else', label: 'someone_else' },
                                        { value: 'collective', label: 'collective' },
                                    ]}
                                />
                                <Input label="When Made" value={form.when_made} onChange={set('when_made')} placeholder="e.g. 2020_2024 or made_to_order" required />
                                <Input label="Shipping Profile ID (Optional)" value={form.shipping_profile_id} onChange={set('shipping_profile_id')} placeholder="Auto-picked from shop if blank" />
                                <Input label="Readiness State ID (Optional)" value={form.readiness_state_id} onChange={set('readiness_state_id')} placeholder="Auto-picked from shop if blank" />
                                <div className="sm:col-span-2">
                                    <ListingPhotoUploader
                                        storeId={storeId}
                                        value={form.image_urls}
                                        onChange={(urls) => setForm((f) => ({ ...f, image_urls: urls }))}
                                        required={form.publish_status === 'live'}
                                        label="Photo URLs"
                                    />
                                </div>
                                <Select
                                    label="status (Optional)"
                                    value={form.publish_status}
                                    onChange={set('publish_status')}
                                    options={[
                                        { value: 'draft', label: 'draft — save unpublished' },
                                        { value: 'live', label: 'live — publish immediately' },
                                    ]}
                                />
                            </div>
                        ) : isTemu ? (
                            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                                <div className="sm:col-span-2">
                                    <Select
                                        label="Vendor Name (Optional)"
                                        value={form.source_vendor_code || ''}
                                        onChange={setVendor}
                                        options={vendorOptions}
                                        required={storeVendors.length > 0}
                                    />
                                </div>
                                <VendorSourceFields
                                    noraSelected={noraSelected}
                                    vevorSelected={vevorSelected}
                                    costwaySelected={costwaySelected}
                                    selectedVendor={selectedVendor}
                                    form={form}
                                    set={set}
                                    urlRequired={false}
                                />
                                <Input label="Marketplace Name (Optional)" value={form.marketplace_name} onChange={set('marketplace_name')} placeholder="e.g. Temu" />
                                <Input label="Store Name (Optional)" value={form.store_name} onChange={set('store_name')} />
                                {!isEdit && (
                                    <Select
                                        label="Action"
                                        value={form.action}
                                        onChange={set('action')}
                                        options={[
                                            { value: 'create', label: 'Create — new listing' },
                                            { value: 'mapped', label: 'Mapped — already on the store' },
                                        ]}
                                    />
                                )}
                                <Input
                                    label="Parent SKU"
                                    placeholder="Temu outGoodsSn — same on every variant"
                                    value={form.product_key}
                                    onChange={set('product_key')}
                                />
                                <Input
                                    label="SKU"
                                    placeholder="Temu outSkuSn; blank uses Parent SKU"
                                    value={form.sku}
                                    onChange={set('sku')}
                                />
                                <div className="sm:col-span-2 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/40 px-3 py-2 text-xs text-slate-600 dark:text-slate-300">
                                    Rows sharing a Parent SKU are sent as one Temu product with several SKUs.
                                    Parent SKU and SKU may be the same when there is no variation.
                                </div>
                                <div className="sm:col-span-2">
                                    <Input label="Title" value={form.title} onChange={set('title')} required />
                                </div>
                                <div className="sm:col-span-2">
                                    <Textarea label="Description" rows={4} value={form.description} onChange={set('description')} required />
                                </div>
                                <Input label="Brand (Optional)" value={form.brand} onChange={set('brand')} />
                                <Input
                                    label="Category"
                                    value={form.category}
                                    onChange={set('category')}
                                    placeholder="Temu leaf catId e.g. 30847"
                                    required
                                />
                                <Input
                                    label="Warehouse ID"
                                    value={form.warehouse_id}
                                    onChange={set('warehouse_id')}
                                    placeholder="From bg.logistics.warehouse.list.get"
                                    required
                                />
                                <Input
                                    label="Shipping Template ID (Optional)"
                                    value={form.shipping_template_id}
                                    onChange={set('shipping_template_id')}
                                />
                                <div className="sm:col-span-2">
                                    <ListingPhotoUploader
                                        storeId={storeId}
                                        value={form.image_urls}
                                        onChange={(urls) => setForm((f) => ({ ...f, image_urls: urls }))}
                                        required
                                        label="Image URLs"
                                    />
                                </div>
                                <Input
                                    label="Variation Img URL (Optional)"
                                    value={form.variation_image_url}
                                    onChange={set('variation_image_url')}
                                    type="url"
                                />
                                <Input label="Barcode (Optional)" value={form.barcode} onChange={set('barcode')} />
                                <Input label="Inventory" type="number" min="0" value={form.inventory} onChange={set('inventory')} required />
                                <Input label="Price" type="number" min="0" step="0.01" value={form.sale_price} onChange={set('sale_price')} required />
                                <Input label="Currency (Optional)" value={form.currency} onChange={set('currency')} placeholder="AUD" />
                                <Input label="Weight (Optional)" value={form.weight} onChange={set('weight')} />
                                <Input label="Weight Unit (Optional)" value={form.weight_unit} onChange={set('weight_unit')} />
                                <Input label="Length (Optional)" value={form.length} onChange={set('length')} />
                                <Input label="Width (Optional)" value={form.width} onChange={set('width')} />
                                <Input label="Height (Optional)" value={form.height} onChange={set('height')} />
                                <Input label="Dimension Unit (Optional)" value={form.dimension_unit} onChange={set('dimension_unit')} />
                                <Input label="Option 1 Name (Optional)" value={form.option_1_name} onChange={set('option_1_name')} />
                                <Input label="Option 1 Value (Optional)" value={form.option_1_value} onChange={set('option_1_value')} />
                                <Input label="Option 2 Name (Optional)" value={form.option_2_name} onChange={set('option_2_name')} />
                                <Input label="Option 2 Value (Optional)" value={form.option_2_value} onChange={set('option_2_value')} />
                                <Input label="Option 3 Name (Optional)" value={form.option_3_name} onChange={set('option_3_name')} />
                                <Input label="Option 3 Value (Optional)" value={form.option_3_value} onChange={set('option_3_value')} />
                                <Select
                                    label="status (Optional)"
                                    value={form.publish_status}
                                    onChange={set('publish_status')}
                                    options={[
                                        { value: 'draft', label: 'draft — save unpublished' },
                                        { value: 'live', label: 'live — put on sale after publish' },
                                    ]}
                                />
                            </div>
                        ) : isMydeal ? (
                            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                                <div className="sm:col-span-2">
                                    <Select
                                        label="Vendor Name (Optional)"
                                        value={form.source_vendor_code || ''}
                                        onChange={setVendor}
                                        options={vendorOptions}
                                        required={storeVendors.length > 0}
                                    />
                                </div>
                                <VendorSourceFields
                                    noraSelected={noraSelected}
                                    vevorSelected={vevorSelected}
                                    costwaySelected={costwaySelected}
                                    selectedVendor={selectedVendor}
                                    form={form}
                                    set={set}
                                    urlRequired={false}
                                />
                                <Input label="Marketplace Name (Optional)" value={form.marketplace_name} onChange={set('marketplace_name')} placeholder="e.g. MyDeal" />
                                <Input label="Store Name (Optional)" value={form.store_name} onChange={set('store_name')} />
                                {!isEdit && (
                                    <Select
                                        label="Action"
                                        value={form.action}
                                        onChange={set('action')}
                                        options={[
                                            { value: 'create', label: 'Create — new listing' },
                                            { value: 'mapped', label: 'Mapped — already on the store' },
                                        ]}
                                    />
                                )}
                                <Input
                                    label="Parent SKU"
                                    placeholder="Same on every size/colour"
                                    value={form.product_key}
                                    onChange={set('product_key')}
                                />
                                <Input
                                    label="SKU"
                                    placeholder="Variation SKU; blank uses Parent SKU"
                                    value={form.sku}
                                    onChange={set('sku')}
                                />
                                <div className="sm:col-span-2 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/40 px-3 py-2 text-xs text-slate-600 dark:text-slate-300">
                                    Standalone: Parent SKU and SKU may be the same. Variations: same Parent SKU
                                    on every size/colour, unique Child SKU per row. Options are optional.
                                </div>
                                <div className="sm:col-span-2">
                                    <Input label="Title" value={form.title} onChange={set('title')} required />
                                </div>
                                <div className="sm:col-span-2">
                                    <Textarea label="Description" rows={4} value={form.description} onChange={set('description')} required />
                                </div>
                                <Input label="Brand (Optional)" value={form.brand} onChange={set('brand')} />
                                <Input label="Tags (Optional)" value={form.tags} onChange={set('tags')} placeholder="comma,separated" />
                                <div className="sm:col-span-2">
                                    <Textarea label="Specifications (Optional)" rows={3} value={form.specifications} onChange={set('specifications')} />
                                </div>
                                <Input label="Condition (Optional)" value={form.condition} onChange={set('condition')} placeholder="New" />
                                <Input label="Category" value={form.category} onChange={set('category')} placeholder="MyDeal Category ID e.g. 3213" required />
                                <Input label="GTIN (Optional)" value={form.gtin} onChange={set('gtin')} />
                                <Input label="MPN (Optional)" value={form.mpn} onChange={set('mpn')} />
                                <ListingPhotoUploader
                                    storeId={storeId}
                                    value={form.image_urls}
                                    onChange={(urls) => setForm((f) => ({ ...f, image_urls: urls }))}
                                    required
                                    label="Image URLs"
                                />
                                <Input label="Inventory" type="number" min="0" value={form.inventory} onChange={set('inventory')} required />
                                <label className="mt-6 flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300">
                                    <input type="checkbox" className="h-4 w-4 rounded border-slate-300" checked={!!form.infinite_quantity} onChange={set('infinite_quantity')} />
                                    Product Unlimited (Optional)
                                </label>
                                <Input label="Price" type="number" min="0" step="0.01" value={form.sale_price} onChange={set('sale_price')} required />
                                <Input label="RRP (Optional)" type="number" min="0" step="0.01" value={form.original_price} onChange={set('original_price')} />
                                <Input label="Weight (Optional)" value={form.weight} onChange={set('weight')} />
                                <Input label="Weight Unit (Optional)" value={form.weight_unit} onChange={set('weight_unit')} />
                                <Input label="Length (Optional)" value={form.length} onChange={set('length')} />
                                <Input label="Height (Optional)" value={form.height} onChange={set('height')} />
                                <Input label="Width (Optional)" value={form.width} onChange={set('width')} />
                                <Input label="Dimension Unit (Optional)" value={form.dimension_unit} onChange={set('dimension_unit')} />
                                <Select
                                    label="Shipping Cost Category"
                                    value={form.shipping_cost_category || 'Flat'}
                                    onChange={set('shipping_cost_category')}
                                    options={[
                                        { value: 'Flat', label: 'Flat' },
                                        { value: 'FlatAnyQty', label: 'FlatAnyQty' },
                                        { value: 'Custom', label: 'Custom' },
                                    ]}
                                />
                                <Input label="Shipping Cost Standard (Optional)" value={form.shipping_cost_standard} onChange={set('shipping_cost_standard')} />
                                <Input label="Custom Freight Scheme ID (Optional)" value={form.custom_freight_scheme_id} onChange={set('custom_freight_scheme_id')} />
                                <label className="mt-6 flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300">
                                    <input type="checkbox" className="h-4 w-4 rounded border-slate-300" checked={!!form.is_direct_import} onChange={set('is_direct_import')} />
                                    Is Direct Import
                                </label>
                                <Input label="Max Days For Delivery" value={form.max_days_for_delivery} onChange={set('max_days_for_delivery')} required />
                                <Input label="Delivery Time" value={form.delivery_time} onChange={set('delivery_time')} required />
                                <label className="mt-6 flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300 sm:col-span-2">
                                    <input type="checkbox" className="h-4 w-4 rounded border-slate-300" checked={!!form.has_48_hours_dispatch} onChange={set('has_48_hours_dispatch')} />
                                    Has 48 Hours Dispatch (Optional)
                                </label>
                                <Input label="Option 1 Name (Optional)" value={form.option_1_name} onChange={set('option_1_name')} />
                                <Input label="Option 1 Value (Optional)" value={form.option_1_value} onChange={set('option_1_value')} />
                                <Input label="Option 2 Name (Optional)" value={form.option_2_name} onChange={set('option_2_name')} />
                                <Input label="Option 2 Value (Optional)" value={form.option_2_value} onChange={set('option_2_value')} />
                                <Input label="Option 3 Name (Optional)" value={form.option_3_name} onChange={set('option_3_name')} />
                                <Input label="Option 3 Value (Optional)" value={form.option_3_value} onChange={set('option_3_value')} />
                            </div>
                        ) : isBunnings ? (
                            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                                <div className="sm:col-span-2">
                                    <Select
                                        label="Vendor Name (Optional)"
                                        value={form.source_vendor_code || ''}
                                        onChange={setVendor}
                                        options={vendorOptions}
                                        required={storeVendors.length > 0}
                                    />
                                    {storeVendors.length === 0 && (
                                        <p className="mt-1 text-xs text-amber-600 dark:text-amber-400">
                                            Add vendors under Edit Store → Price, then create listings for scrape routing.
                                        </p>
                                    )}
                                </div>
                                <VendorSourceFields
                                    noraSelected={noraSelected}
                                    vevorSelected={vevorSelected}
                                    costwaySelected={costwaySelected}
                                    selectedVendor={selectedVendor}
                                    form={form}
                                    set={set}
                                    urlRequired={!!selectedVendor}
                                />
                                <Input label="Marketplace Name (Optional)" value={form.marketplace_name} onChange={set('marketplace_name')} placeholder="e.g. Bunnings" />
                                <Input label="Store Name (Optional)" value={form.store_name} onChange={set('store_name')} />
                                {!isEdit && (
                                    <Select
                                        label="Action"
                                        value={form.action}
                                        onChange={set('action')}
                                        options={[
                                            { value: 'create', label: 'Create — new listing' },
                                            { value: 'mapped', label: 'Mapped — already on the store' },
                                        ]}
                                    />
                                )}
                                <Input
                                    label="VARIANT_GROUP_CODE"
                                    placeholder="Same on every size/colour"
                                    value={form.product_key}
                                    onChange={set('product_key')}
                                />
                                <Input
                                    label="sku / product-id"
                                    placeholder="Offer SKU; also sent as product-id"
                                    value={form.sku}
                                    onChange={set('sku')}
                                />
                                <div className="sm:col-span-2 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/40 px-3 py-2 text-xs text-slate-600 dark:text-slate-300">
                                    Standalone: fill <span className="font-medium">VARIANT_GROUP_CODE</span> (sku can be blank).
                                    Variations: same VARIANT_GROUP_CODE on every size/colour, unique sku per row, Option Name/Value
                                    (e.g. Size / M).
                                </div>
                                <Input
                                    label="Option 1 Name (Optional)"
                                    placeholder="e.g. Size"
                                    value={form.option_1_name}
                                    onChange={set('option_1_name')}
                                />
                                <Input
                                    label="Option 1 Value (Optional)"
                                    placeholder="e.g. M"
                                    value={form.option_1_value}
                                    onChange={set('option_1_value')}
                                />
                                <Input
                                    label="Option 2 Name (Optional)"
                                    placeholder="e.g. Colour"
                                    value={form.option_2_name}
                                    onChange={set('option_2_name')}
                                />
                                <Input
                                    label="Option 2 Value (Optional)"
                                    placeholder="e.g. Red"
                                    value={form.option_2_value}
                                    onChange={set('option_2_value')}
                                />
                                <Input
                                    label="Option 3 Name (Optional)"
                                    placeholder="Optional"
                                    value={form.option_3_name}
                                    onChange={set('option_3_name')}
                                />
                                <Input
                                    label="Option 3 Value (Optional)"
                                    placeholder="Optional"
                                    value={form.option_3_value}
                                    onChange={set('option_3_value')}
                                />
                                <Input
                                    label="Option 4 Name (Optional)"
                                    placeholder="Optional"
                                    value={form.option_4_name}
                                    onChange={set('option_4_name')}
                                />
                                <Input
                                    label="Option 4 Value (Optional)"
                                    placeholder="Optional"
                                    value={form.option_4_value}
                                    onChange={set('option_4_value')}
                                />
                                <div className="sm:col-span-2">
                                    <Input
                                        label="Variation Img URL (Optional)"
                                        placeholder="https://… (image for this size/colour)"
                                        value={form.variation_image_url}
                                        onChange={set('variation_image_url')}
                                    />
                                </div>
                                <div className="sm:col-span-2">
                                    <Input label="DISPLAY_NAME" value={form.title} onChange={set('title')} required />
                                </div>
                                <div className="sm:col-span-2">
                                    <Textarea label="PRODUCT_DESCRIPTION" rows={4} value={form.description} onChange={set('description')} required />
                                </div>
                                <Input label="BRAND" value={form.brand} onChange={set('brand')} required />
                                <BunningsCategorySelect
                                    storeId={storeId}
                                    value={form.category}
                                    onChange={(code) =>
                                        setForm((f) => ({
                                            ...f,
                                            category: code,
                                            attributes: code === f.category ? f.attributes : {},
                                        }))
                                    }
                                    required
                                />
                                <BunningsAttributeFields
                                    storeId={storeId}
                                    hierarchy={form.category}
                                    value={form.attributes}
                                    onChange={(attrs) => setForm((f) => ({ ...f, attributes: attrs }))}
                                />
                                <Input label="GTIN" value={form.gtin} onChange={set('gtin')} />
                                <Input label="MPN (Optional)" value={form.mpn} onChange={set('mpn')} />
                                <ListingPhotoUploader
                                    storeId={storeId}
                                    value={form.image_urls}
                                    onChange={(urls) => setForm((f) => ({ ...f, image_urls: urls }))}
                                    required
                                    label="Images"
                                />
                                <Input label="quantity" type="number" min="0" value={form.inventory} onChange={set('inventory')} required disabled={form.infinite_quantity} />
                                <label className="mt-6 flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300">
                                    <input type="checkbox" className="h-4 w-4 rounded border-slate-300" checked={!!form.infinite_quantity} onChange={set('infinite_quantity')} />
                                    Infinite Quantity (Optional)
                                </label>
                                <Input label="price" type="number" min="0" step="0.01" value={form.sale_price} onChange={set('sale_price')} required />
                                <Input label="RRP (Optional)" type="number" min="0" step="0.01" value={form.original_price} onChange={set('original_price')} />
                                <BunningsLogisticSelect
                                    storeId={storeId}
                                    value={form.logistic_class}
                                    onChange={(code) => setForm((f) => ({ ...f, logistic_class: code }))}
                                    required
                                />
                                <Input label="leadtime-to-ship" type="number" min="1" step="1" value={form.leadtime_to_ship} onChange={set('leadtime_to_ship')} placeholder="2" />
                                <Input label="Weight (Optional)" value={form.weight} onChange={set('weight')} />
                                <Input label="Weight Unit (Optional)" value={form.weight_unit} onChange={set('weight_unit')} />
                                <Input label="Length (Optional)" value={form.length} onChange={set('length')} />
                                <Input label="Height (Optional)" value={form.height} onChange={set('height')} />
                                <Input label="Width (Optional)" value={form.width} onChange={set('width')} />
                                <Input label="Dimension Unit (Optional)" value={form.dimension_unit} onChange={set('dimension_unit')} />
                                <p className="sm:col-span-2 text-xs text-slate-500 dark:text-slate-400">
                                    Create sends a product import then an offer. If Bunnings already has the SKU, Publish skips the product file and only sends price and stock. Mapped SKUs skip the product import and only update the offer. The first image is PRIMARY_IMAGE. Extra images are sent as Bunnings additional images. DISPLAY_NAME, PRODUCT_DESCRIPTION, BRAND, and GTIN are sent with the Bunnings operator codes. New products may wait for Bunnings review before they are live.
                                </p>
                            </div>
                        ) : (
                            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                                <div className="sm:col-span-2">
                                    <Select
                                        label="Vendor Name (Optional)"
                                        value={form.source_vendor_code || ''}
                                        onChange={setVendor}
                                        options={vendorOptions}
                                        required={storeVendors.length > 0}
                                    />
                                    {storeVendors.length === 0 && (
                                        <p className="mt-1 text-xs text-amber-600 dark:text-amber-400">
                                            Add vendors under Edit Store → Price, then create listings for scrape routing.
                                        </p>
                                    )}
                                </div>
                                <VendorSourceFields
                                    noraSelected={noraSelected}
                                    vevorSelected={vevorSelected}
                                    costwaySelected={costwaySelected}
                                    selectedVendor={selectedVendor}
                                    form={form}
                                    set={set}
                                    urlRequired={!!selectedVendor}
                                />
                                <Input
                                    label="Marketplace Name (Optional)"
                                    value={form.marketplace_name}
                                    onChange={set('marketplace_name')}
                                    placeholder="e.g. Lasoo"
                                />
                                <Input
                                    label="Store Name (Optional)"
                                    value={form.store_name}
                                    onChange={set('store_name')}
                                    placeholder="Defaults to this store"
                                />
                                {!isEdit && (
                                    <Select
                                        label="Action"
                                        value={form.action}
                                        onChange={set('action')}
                                        options={[
                                            { value: 'create', label: 'Create — new listing' },
                                            { value: 'mapped', label: 'Mapped — already on the store' },
                                        ]}
                                    />
                                )}
                                <Input
                                    label="Parent SKU"
                                    placeholder="Same on every size/colour"
                                    value={form.product_key}
                                    onChange={set('product_key')}
                                />
                                <Input
                                    label="SKU"
                                    placeholder="Variation SKU; blank uses Parent SKU"
                                    value={form.sku}
                                    onChange={set('sku')}
                                />
                                <div className="sm:col-span-2 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/40 px-3 py-2 text-xs text-slate-600 dark:text-slate-300">
                                    Standalone: fill <span className="font-medium">Parent SKU</span> (SKU can be blank).
                                    Variations: same Parent SKU, unique SKU per size/colour, Option Name/Value pairs, and{' '}
                                    <span className="font-medium">Variation Img URL</span> per variant.
                                </div>
                                <Input
                                    label="Option 1 Name (Optional)"
                                    placeholder="e.g. Size"
                                    value={form.option_1_name}
                                    onChange={set('option_1_name')}
                                />
                                <Input
                                    label="Option 1 Value (Optional)"
                                    placeholder="e.g. XL"
                                    value={form.option_1_value}
                                    onChange={set('option_1_value')}
                                />
                                <Input
                                    label="Option 2 Name (Optional)"
                                    placeholder="e.g. Color"
                                    value={form.option_2_name}
                                    onChange={set('option_2_name')}
                                />
                                <Input
                                    label="Option 2 Value (Optional)"
                                    placeholder="e.g. Blue"
                                    value={form.option_2_value}
                                    onChange={set('option_2_value')}
                                />
                                <Input
                                    label="Option 3 Name (Optional)"
                                    placeholder="Optional"
                                    value={form.option_3_name}
                                    onChange={set('option_3_name')}
                                />
                                <Input
                                    label="Option 3 Value (Optional)"
                                    placeholder="Optional"
                                    value={form.option_3_value}
                                    onChange={set('option_3_value')}
                                />
                                {!isShopify && (
                                    <>
                                        <Input
                                            label="Option 4 Name (Optional)"
                                            placeholder="Optional"
                                            value={form.option_4_name}
                                            onChange={set('option_4_name')}
                                        />
                                        <Input
                                            label="Option 4 Value (Optional)"
                                            placeholder="Optional"
                                            value={form.option_4_value}
                                            onChange={set('option_4_value')}
                                        />
                                    </>
                                )}
                                <div className="sm:col-span-2">
                                    <Input
                                        label="Variation Img URL (Optional)"
                                        placeholder="https://… (required for multi-variant rows)"
                                        value={form.variation_image_url}
                                        onChange={set('variation_image_url')}
                                    />
                                </div>
                                <div className="sm:col-span-2">
                                    <Input label="Title" value={form.title} onChange={set('title')} required />
                                </div>
                                <div className="sm:col-span-2">
                                    <Textarea label={isShopify ? 'Description (Optional)' : 'Description'} rows={4} value={form.description} onChange={set('description')} required={!isShopify} />
                                </div>
                                <Input label={isShopify ? 'Vendor / Brand (Optional)' : 'Brand'} value={form.brand} onChange={set('brand')} required={!isShopify} />
                                <Input label={isShopify ? 'Product type (Optional)' : 'Category (Optional)'} placeholder="e.g. Apparel > T-Shirts" value={form.category} onChange={set('category')} />
                                <Input label="Barcode (Optional)" value={form.barcode} onChange={set('barcode')} />
                                <ListingPhotoUploader
                                    storeId={storeId}
                                    value={form.image_urls}
                                    onChange={(urls) => setForm((f) => ({ ...f, image_urls: urls }))}
                                    required={!isShopify}
                                    label="Image URLs"
                                />
                                <Input
                                    label="Inventory"
                                    type="number"
                                    min="0"
                                    step="1"
                                    value={form.inventory}
                                    onChange={set('inventory')}
                                    disabled={form.infinite_quantity}
                                />
                                <label className="mt-6 flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300">
                                    <input
                                        type="checkbox"
                                        className="h-4 w-4 rounded border-slate-300"
                                        checked={form.infinite_quantity}
                                        onChange={set('infinite_quantity')}
                                    />
                                    Infinite Quantity (Optional)
                                </label>
                                <Input
                                    label={isShopify ? 'Original Price (Optional, compare-at)' : 'Original Price (Optional)'}
                                    type="number"
                                    min="0"
                                    step="0.01"
                                    value={form.original_price}
                                    onChange={set('original_price')}
                                />
                                <Input
                                    label="Sale Price"
                                    type="number"
                                    min="0"
                                    step="0.01"
                                    value={form.sale_price}
                                    onChange={set('sale_price')}
                                    required
                                />
                                {isShopify && (
                                    <>
                                        <Input
                                            label="Tags (Optional)"
                                            placeholder="e.g. summer, cotton"
                                            value={form.tags}
                                            onChange={set('tags')}
                                        />
                                        <Select
                                            label="status (Optional)"
                                            value={form.publish_status}
                                            onChange={set('publish_status')}
                                            options={[
                                                { value: 'draft', label: 'draft — created hidden on Shopify' },
                                                { value: 'live', label: 'live — Active and on the Online Store' },
                                            ]}
                                        />
                                    </>
                                )}
                            </div>
                        )}
                    </div>
                    <div className="flex shrink-0 items-center justify-end gap-2 border-t border-slate-200 dark:border-slate-700 px-6 py-4">
                        <Button variant="secondary" type="button" onClick={onClose} disabled={saving}>
                            Cancel
                        </Button>
                        <Button variant="primary" type="submit" disabled={saving}>
                            {saving
                                ? (willPushLasoo ? 'Saving and pushing…' : 'Saving…')
                                : isEdit
                                    ? (willPushLasoo ? 'Save and push to Lasoo' : 'Save changes')
                                    : 'Create listing'}
                        </Button>
                    </div>
                </form>
            </div>
        </div>
    );
}
