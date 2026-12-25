import { useState, useEffect } from 'react';
import { X, Plus, Trash2, Copy } from 'lucide-react';
import Button from '../ui/Button';
import Input from '../ui/Input';
import Select from '../ui/Select';
import { getMarketplaces, getVendors, updateStore } from '../../services/storeService';
import { validateVendorPriceSettings } from '../../utils/priceRangeValidation';
import MydealSetupFields from './MydealSetupFields';
import MydealUploadModal from '../catalog/MydealUploadModal';
import LasooConnectionFields from './LasooConnectionFields';
import BunningsConnectionFields from './BunningsConnectionFields';
import TemuConnectionFields, { buildTemuPayload, emptyTemuFields } from './TemuConnectionFields';
import NoraInventoryUploadField, { inventoryFileKind, uploadInventoryFile } from './NoraInventoryUploadField';
import AutoPurchasingStep, { autoBuyRowsFromStore, buildAutoBuyPayload } from './AutoPurchasingStep';
import {
    AutoSchedulingStep,
    buildSchedulePayloads,
    emptyScheduleFields,
    scheduleFieldsFromStore,
    validateScheduleFields,
} from './ScheduleCard';
import ShopifyConnectFields, {
    buildShopifyPayload,
    shopifyFieldsFromStore,
    validateShopifyFields,
} from './ShopifyConnectFields';
import ShopifyStoreFields, {
    buildShopifyStorePayload,
    validateShopifyStoreFields,
} from './ShopifyStoreFields';
import ShopifyProductsPanel from './ShopifyProductsPanel';
import FileDropzone from '../ui/FileDropzone';

const LASOO_DEFAULT_STAGING_URL = 'https://stage.api.lasoo.com.au';
const LASOO_DEFAULT_PRODUCTION_URL = 'https://api.lasoo.com.au';
const BUNNINGS_DEFAULT_PRODUCTION_URL = 'https://bunnings-prod.mirakl.net';

const emptyPriceRange = () => ({ from_value: 0, to_value: null, margin_type: 'percentage', margin_percentage: 25 });
const emptyInventoryRange = () => ({ from_value: 0, to_value: 999999999, range_type: 'multiplier', multiplier: 0.5, fixed_value: null });

const TIMEZONE_OPTIONS = {
    USA: [
        { value: 'America/New_York', label: 'Eastern (New York)' },
        { value: 'America/Chicago', label: 'Central (Chicago)' },
        { value: 'America/Denver', label: 'Mountain (Denver)' },
        { value: 'America/Los_Angeles', label: 'Pacific (Los Angeles)' },
    ],
    AU: [
        { value: 'Australia/Sydney', label: 'Sydney (AEST)' },
        { value: 'Australia/Melbourne', label: 'Melbourne (AEST)' },
        { value: 'Australia/Perth', label: 'Perth (AWST)' },
        { value: 'Australia/Brisbane', label: 'Brisbane (AEST)' },
    ],
};

function storeToForm(store) {
    if (!store) return {
        name: '',
        api_token: '',
        mydeal_setup_method: 'upload',
        mydeal_environment: 'sandbox',
        mydeal_sandbox_base_url: '',
        mydeal_sandbox_client_id: '',
        mydeal_sandbox_client_secret: '',
        mydeal_sandbox_seller_id: '',
        mydeal_sandbox_seller_token: '',
        mydeal_production_base_url: '',
        mydeal_production_client_id: '',
        mydeal_production_client_secret: '',
        mydeal_production_seller_id: '',
        mydeal_production_seller_token: '',
        lasoo_environment: 'staging',
        lasoo_staging_base_url: LASOO_DEFAULT_STAGING_URL,
        lasoo_staging_auth_key: '',
        lasoo_production_base_url: LASOO_DEFAULT_PRODUCTION_URL,
        lasoo_production_auth_key: '',
        bunnings_environment: 'production',
        bunnings_staging_base_url: '',
        bunnings_staging_shop_key: '',
        bunnings_production_base_url: BUNNINGS_DEFAULT_PRODUCTION_URL,
        bunnings_production_shop_key: '',
        ...emptyTemuFields(),
        ...shopifyFieldsFromStore(null),
        vendor_price_settings: [],
        vendor_inventory_settings: [],
        ...emptyScheduleFields('America/New_York'),
        schedule_enabled: false,
    };
    const sched = store.sync_schedule;
    return {
        name: store.name || '',
        api_token: '',
        kogan_auth_method: 'json',
        kogan_sheet_id: store.kogan_sheet_id || '',
        kogan_tab_name: store.kogan_tab_name || '',
        kogan_service_account_json: '',
        mydeal_setup_method: store.mydeal_setup_method || 'upload',
        mydeal_environment: store.mydeal_environment || 'sandbox',
        mydeal_sandbox_base_url: store.mydeal_sandbox_base_url || '',
        mydeal_sandbox_client_id: '',
        mydeal_sandbox_client_secret: '',
        mydeal_sandbox_seller_id: '',
        mydeal_sandbox_seller_token: '',
        mydeal_production_base_url: store.mydeal_production_base_url || '',
        mydeal_production_client_id: '',
        mydeal_production_client_secret: '',
        mydeal_production_seller_id: '',
        mydeal_production_seller_token: '',
        lasoo_environment: store.lasoo_environment || 'staging',
        lasoo_staging_base_url: store.lasoo_staging_base_url || LASOO_DEFAULT_STAGING_URL,
        lasoo_staging_auth_key: '',
        lasoo_production_base_url: store.lasoo_production_base_url || LASOO_DEFAULT_PRODUCTION_URL,
        lasoo_production_auth_key: '',
        bunnings_environment: store.bunnings_environment || 'production',
        bunnings_staging_base_url: store.bunnings_staging_base_url || '',
        bunnings_staging_shop_key: '',
        bunnings_production_base_url: store.bunnings_production_base_url || BUNNINGS_DEFAULT_PRODUCTION_URL,
        bunnings_production_shop_key: '',
        ...emptyTemuFields(),
        region: store.region || 'USA',
        auto_buy_vendors: autoBuyRowsFromStore(store),
        temu_region: store.region === 'USA' ? 'us' : (store.temu_region || 'au'),
        temu_base_url: store.temu_base_url || '',
        temu_mall_id: store.temu_mall_id || '',
        ...shopifyFieldsFromStore(store),
        vendor_price_settings: (store.vendor_price_settings || []).map((vp) => ({
            vendor_id: vp.vendor || vp.vendor_id,
            purchase_tax_percentage: vp.purchase_tax_percentage ?? 0,
            marketplace_fees_percentage: vp.marketplace_fees_percentage ?? 0,
            mydeal_rrp_margin_percentage: vp.mydeal_rrp_margin_percentage ?? '',
            kogan_price_margin_percentage: vp.kogan_price_margin_percentage ?? '',
            rounding_option: vp.rounding_option || 'none',
            continuous_update: !!vp.continuous_update,
            range_margins: (vp.range_margins || []).map((r) => ({
                from_value: r.from_value ?? 0,
                to_value: r.to_value ?? null,
                margin_type: r.margin_type || 'percentage',
                margin_percentage: parseFloat(r.margin_percentage) || 0,
            })),
        })),
        vendor_inventory_settings: (store.vendor_inventory_settings || []).map((vi) => ({
            vendor_id: vi.vendor || vi.vendor_id,
            range_multipliers: (vi.range_multipliers || []).map((r) => ({
                from_value: r.from_value ?? 0,
                to_value: r.to_value !== null && r.to_value !== undefined ? r.to_value : '',
                range_type: r.range_type ?? 'multiplier',
                multiplier: r.multiplier ?? 0.5,
                fixed_value: r.fixed_value ?? null,
            })),
            nora_inventory_file_name: vi.nora_inventory_file_name || '',
            has_nora_inventory_file: !!vi.has_nora_inventory_file,
            nora_inventory_uploaded_at: vi.nora_inventory_uploaded_at || null,
        })),
        ...scheduleFieldsFromStore(
            store,
            sched?.timezone || (store.region === 'AU' ? 'Australia/Sydney' : 'America/New_York'),
        ),
    };
}

export default function StoreSettingsModal({ open, onClose, onSuccess, store = null, marketplaces: extMarketplaces = [] }) {
    const [step, setStep] = useState(1);
    const [marketplaces, setMarketplaces] = useState([]);
    const [vendors, setVendors] = useState([]);
    const [selectedVendorPrice, setSelectedVendorPrice] = useState('');
    const [selectedVendorInventory, setSelectedVendorInventory] = useState('');
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [mydealUploadOpen, setMydealUploadOpen] = useState(false);
    const [form, setForm] = useState(storeToForm(store));

    useEffect(() => {
        if (open && store) {
            if (extMarketplaces.length) setMarketplaces(extMarketplaces);
            else getMarketplaces().then((r) => setMarketplaces(Array.isArray(r.data) ? r.data : []));
            getVendors().then((r) => setVendors(Array.isArray(r.data) ? r.data : []));
            setStep(1);
            setSelectedVendorPrice('');
            setSelectedVendorInventory('');
            setForm(storeToForm(store));
        }
    }, [open, store, extMarketplaces.length]);

    const usedPriceVendorIds = form.vendor_price_settings.map((v) => v.vendor_id).filter(Boolean);
    const usedInventoryVendorIds = form.vendor_inventory_settings.map((v) => v.vendor_id).filter(Boolean);
    const priceVendorIdSet = new Set(usedPriceVendorIds.map((id) => String(id)));
    const inventoryVendorIdSet = new Set(usedInventoryVendorIds.map((id) => String(id)));
    const priceVendorsMissingInventory = [...priceVendorIdSet].filter((id) => !inventoryVendorIdSet.has(id));
    const scheduleVendorOptions = (() => {
        const seen = new Set();
        const out = [];
        const add = (id, name) => {
            const key = String(id || '');
            if (!key || seen.has(key)) return;
            seen.add(key);
            out.push({ value: key, label: name || key });
        };
        usedPriceVendorIds.forEach((id) => add(id, vendors.find((v) => String(v.id) === String(id))?.name));
        const vs = store?.vendor_schedules || {};
        [...(vs.scrape || []), ...(vs.update || [])].forEach((r) => add(r.vendor_id, r.vendor_name));
        return out.sort((a, b) => a.label.localeCompare(b.label));
    })();

    const addVendorPrice = (vendorId) => {
        const vid = vendorId || selectedVendorPrice;
        if (!vid) {
            setForm((f) => ({
                ...f,
                vendor_price_settings: [...f.vendor_price_settings, { vendor_id: '', purchase_tax_percentage: 0, marketplace_fees_percentage: 0, rounding_option: 'none', continuous_update: false, range_margins: [emptyPriceRange()] }],
            }));
            return;
        }
        setSelectedVendorPrice('');
        if (vid === '__all__') {
            const toAdd = vendors.filter((v) => !usedPriceVendorIds.includes(v.id)).map((v) => ({ vendor_id: v.id, purchase_tax_percentage: 0, marketplace_fees_percentage: 0, rounding_option: 'none', continuous_update: false, range_margins: [emptyPriceRange()] }));
            if (toAdd.length === 0) return;
            setForm((f) => ({ ...f, vendor_price_settings: [...f.vendor_price_settings, ...toAdd] }));
            return;
        }
        if (usedPriceVendorIds.includes(vid)) return;
        setForm((f) => ({
            ...f,
            vendor_price_settings: [...f.vendor_price_settings, { vendor_id: vid, purchase_tax_percentage: 0, marketplace_fees_percentage: 0, rounding_option: 'none', continuous_update: false, range_margins: [emptyPriceRange()] }],
        }));
    };
    const removeVendorPrice = (i) => setForm((f) => ({ ...f, vendor_price_settings: f.vendor_price_settings.filter((_, idx) => idx !== i) }));
    const duplicateVendorPrice = (i) => setForm((f) => {
        const src = f.vendor_price_settings[i];
        if (!src) return f;
        const cloned = {
            ...src,
            id: undefined,
            vendor_id: '',
            range_margins: (src.range_margins || []).map((rm) => ({
                ...rm,
                id: undefined,
                price_range_id: undefined,
            })),
        };
        const next = [...f.vendor_price_settings];
        next.splice(i + 1, 0, cloned);
        return { ...f, vendor_price_settings: next };
    });
    const updateVendorPrice = (i, field, value) => {
        setForm((f) => {
            const next = [...f.vendor_price_settings];
            next[i] = { ...next[i], [field]: value };
            return { ...f, vendor_price_settings: next };
        });
    };
    const addPriceRange = (vendorIdx) => {
        setForm((f) => {
            const next = [...f.vendor_price_settings];
            const margins = [...(next[vendorIdx].range_margins || [])];
            const last = margins[margins.length - 1];
            let nextFrom = 0;
            if (last && last.to_value !== '' && last.to_value != null && String(last.to_value).trim().toUpperCase() !== 'MAX') {
                const t = parseFloat(String(last.to_value));
                if (Number.isFinite(t)) nextFrom = t;
            }
            margins.push({ from_value: nextFrom, to_value: null, margin_type: 'percentage', margin_percentage: 25 });
            next[vendorIdx] = { ...next[vendorIdx], range_margins: margins };
            return { ...f, vendor_price_settings: next };
        });
    };
    const removePriceRange = (vendorIdx, rangeIdx) => {
        setForm((f) => {
            const next = [...f.vendor_price_settings];
            const ranges = (next[vendorIdx].range_margins || []).filter((_, i) => i !== rangeIdx);
            next[vendorIdx] = { ...next[vendorIdx], range_margins: ranges.length ? ranges : [emptyPriceRange()] };
            return { ...f, vendor_price_settings: next };
        });
    };
    const updatePriceRange = (vendorIdx, rangeIdx, field, value) => {
        setForm((f) => {
            const next = [...f.vendor_price_settings];
            const ranges = [...(next[vendorIdx].range_margins || [])];
            ranges[rangeIdx] = { ...ranges[rangeIdx], [field]: value };
            next[vendorIdx] = { ...next[vendorIdx], range_margins: ranges };
            return { ...f, vendor_price_settings: next };
        });
    };

    const addVendorInventory = (vendorId) => {
        const vid = vendorId || selectedVendorInventory;
        if (!vid) {
            setForm((f) => ({
                ...f,
                vendor_inventory_settings: [...f.vendor_inventory_settings, { vendor_id: '', range_multipliers: [emptyInventoryRange()] }],
            }));
            return;
        }
        setSelectedVendorInventory('');
        if (vid === '__all__') {
            const toAdd = vendors.filter((v) => !usedInventoryVendorIds.includes(v.id)).map((v) => ({ vendor_id: v.id, range_multipliers: [emptyInventoryRange()] }));
            if (toAdd.length === 0) return;
            setForm((f) => ({ ...f, vendor_inventory_settings: [...f.vendor_inventory_settings, ...toAdd] }));
            return;
        }
        if (usedInventoryVendorIds.includes(vid)) return;
        setForm((f) => ({
            ...f,
            vendor_inventory_settings: [...f.vendor_inventory_settings, { vendor_id: vid, range_multipliers: [emptyInventoryRange()] }],
        }));
    };
    const removeVendorInventory = (i) => setForm((f) => ({ ...f, vendor_inventory_settings: f.vendor_inventory_settings.filter((_, idx) => idx !== i) }));
    const duplicateVendorInventory = (i) => setForm((f) => {
        const src = f.vendor_inventory_settings[i];
        if (!src) return f;
        const cloned = {
            vendor_id: '',
            range_multipliers: (src.range_multipliers || []).map((rm) => ({
                from_value: rm.from_value ?? 0,
                to_value: rm.to_value !== null && rm.to_value !== undefined ? rm.to_value : '',
                range_type: rm.range_type ?? 'multiplier',
                multiplier: rm.multiplier ?? 0.5,
                fixed_value: rm.fixed_value ?? null,
            })),
        };
        const next = [...f.vendor_inventory_settings];
        next.splice(i + 1, 0, cloned);
        return { ...f, vendor_inventory_settings: next };
    });
    const updateVendorInventory = (i, field, value) => {
        setForm((f) => {
            const next = [...f.vendor_inventory_settings];
            next[i] = { ...next[i], [field]: value };
            return { ...f, vendor_inventory_settings: next };
        });
    };
    const addInventoryRange = (vendorIdx) => {
        setForm((f) => {
            const next = [...f.vendor_inventory_settings];
            next[vendorIdx] = { ...next[vendorIdx], range_multipliers: [...(next[vendorIdx].range_multipliers || []), emptyInventoryRange()] };
            return { ...f, vendor_inventory_settings: next };
        });
    };
    const removeInventoryRange = (vendorIdx, rangeIdx) => {
        setForm((f) => {
            const next = [...f.vendor_inventory_settings];
            const ranges = (next[vendorIdx].range_multipliers || []).filter((_, i) => i !== rangeIdx);
            next[vendorIdx] = { ...next[vendorIdx], range_multipliers: ranges.length ? ranges : [emptyInventoryRange()] };
            return { ...f, vendor_inventory_settings: next };
        });
    };
    const updateInventoryRange = (vendorIdx, rangeIdx, field, value) => {
        setForm((f) => {
            const next = [...f.vendor_inventory_settings];
            const ranges = [...(next[vendorIdx].range_multipliers || [])];
            ranges[rangeIdx] = { ...ranges[rangeIdx], [field]: value };
            next[vendorIdx] = { ...next[vendorIdx], range_multipliers: ranges };
            return { ...f, vendor_inventory_settings: next };
        });
    };

    const regionTimezones = TIMEZONE_OPTIONS[store?.region] || TIMEZONE_OPTIONS.USA;
    const isManaged = (store?.management_mode || '') === 'full_store';
    const isKogan = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'kogan';
    const isMydeal = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'mydeal';
    const isSears = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'sears';
    const isWalmart = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'walmart';
    const isEtsy = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'etsy';
    const isLasoo = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'lasoo';
    const isBunnings = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'bunnings';
    const isTemu = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'temu';
    const isShopifyStore = (store?.marketplace_name || store?.marketplace_code || '').toString().trim().toLowerCase() === 'shopify';
    const marketplaceCode = (store?.marketplace_code || store?.marketplace_name || '').toString().trim().toLowerCase();
    const showShopifyConnect = isManaged && ['reverb', 'lasoo', 'mydeal', 'etsy', 'bunnings', 'temu'].includes(marketplaceCode);
    const showRrpDiscount = isMydeal || isSears || isKogan;
    // Store / Price / Inventory / Auto Scheduling / Auto Purchasing (managed stores too).
    const maxStep = 5;
    // Vendor times are for inventory-only stores.
    // Vendor times: inventory-only and managed stores (managed listings match the vendor by its code).
    const scheduleAllowVendors = true;
    // Lasoo managed: vendors optional (same as create). Reverb managed: required.
    const vendorsOptional = isManaged && (isLasoo || isBunnings || isTemu);
    const credentialsLabel = isSears
        ? 'Sears credentials (JSON)'
        : isWalmart
            ? 'Walmart credentials (JSON)'
            : isEtsy
                ? 'Etsy credentials (JSON)'
                : 'API Token / Credentials JSON';
    const credentialsPlaceholder = isSears
        ? '{"seller_id":"...","email":"...","secret_key":"...","location_id":"..."}'
        : isWalmart
            ? '{"client_id":"...","client_secret":"..."}'
            : isEtsy
                ? '{"api_key":"keystring:shared_secret","access_token":"...","refresh_token":"...","shop_id":"..."}'
                : 'Leave blank to keep current token';
    const mydealSetup = (form.mydeal_setup_method || 'upload') === 'api' ? 'api' : 'upload';
    const koganAuth = (form.kogan_auth_method || 'json') === 'token' ? 'token' : 'json';

    const buildPayload = () => {
        const payload = {
            name: form.name.trim(),
            ...buildAutoBuyPayload(form),
            ...buildSchedulePayloads(form, { allowVendors: scheduleAllowVendors }),
        };

        if (isLasoo) {
            payload.lasoo_environment = form.lasoo_environment || 'staging';
            payload.lasoo_staging_base_url = form.lasoo_staging_base_url?.trim() || LASOO_DEFAULT_STAGING_URL;
            payload.lasoo_production_base_url = form.lasoo_production_base_url?.trim() || '';
            if (form.lasoo_staging_auth_key?.trim()) {
                payload.lasoo_staging_auth_key = form.lasoo_staging_auth_key.trim();
            }
            if (form.lasoo_production_auth_key?.trim()) {
                payload.lasoo_production_auth_key = form.lasoo_production_auth_key.trim();
            }
        }

        if (isBunnings) {
            payload.bunnings_environment = form.bunnings_environment || 'production';
            payload.bunnings_staging_base_url = form.bunnings_staging_base_url?.trim() || '';
            payload.bunnings_production_base_url = form.bunnings_production_base_url?.trim() || BUNNINGS_DEFAULT_PRODUCTION_URL;
            if (form.bunnings_staging_shop_key?.trim()) {
                payload.bunnings_staging_shop_key = form.bunnings_staging_shop_key.trim();
            }
            if (form.bunnings_production_shop_key?.trim()) {
                payload.bunnings_production_shop_key = form.bunnings_production_shop_key.trim();
            }
        }

        if (isTemu) {
            Object.assign(payload, buildTemuPayload(form));
        }

        if (isShopifyStore) {
            Object.assign(payload, buildShopifyStorePayload(form, store));
        }

        if (isMydeal) {
            const method = isManaged ? 'api' : mydealSetup;
            payload.mydeal_setup_method = method;
            if (method === 'api') {
                const env = form.mydeal_environment || 'sandbox';
                const prefix = env === 'production' ? 'mydeal_production' : 'mydeal_sandbox';
                payload.mydeal_environment = env;
                if (form[`${prefix}_base_url`]?.trim()) {
                    payload[`${prefix}_base_url`] = form[`${prefix}_base_url`].trim();
                }
                for (const key of ['client_id', 'client_secret', 'seller_id', 'seller_token']) {
                    const field = `${prefix}_${key}`;
                    if (form[field]?.trim()) payload[field] = form[field].trim();
                }
            }
        }

        payload.vendor_price_settings = form.vendor_price_settings.map((vp) => {
            const ranges = vp.range_margins || [];
            const allDirect = ranges.length > 0 && ranges.every((r) => r.margin_type === 'direct');
            return {
                vendor_id: vp.vendor_id,
                purchase_tax_percentage: allDirect ? 0 : (parseFloat(vp.purchase_tax_percentage) || 0),
                marketplace_fees_percentage: allDirect ? 0 : (parseFloat(vp.marketplace_fees_percentage) || 0),
                rounding_option: vp.rounding_option || 'none',
                continuous_update: !!vp.continuous_update,
                mydeal_rrp_margin_percentage: showRrpDiscount
                    ? (parseFloat(vp.mydeal_rrp_margin_percentage) || 0)
                    : undefined,
                kogan_price_margin_percentage: isKogan
                    ? (parseFloat(vp.kogan_price_margin_percentage) || 0)
                    : undefined,
                range_margins: ranges.map((r) => ({
                    from_value: parseFloat(r.from_value) || 0,
                    to_value: r.to_value === '' || r.to_value === 'MAX' ? null : parseFloat(r.to_value),
                    margin_type: r.margin_type || 'percentage',
                    margin_percentage: parseFloat(r.margin_percentage) || 0,
                })),
            };
        }).filter((vp) => vp.vendor_id);
        payload.vendor_inventory_settings = form.vendor_inventory_settings.map((vi) => ({
            vendor_id: vi.vendor_id ? String(vi.vendor_id) : undefined,
            range_multipliers: (vi.range_multipliers || []).map((r) => ({
                from_value: parseFloat(r.from_value) || 0,
                to_value: r.to_value === '' || r.to_value === 'MAX' ? null : parseFloat(r.to_value),
                range_type: r.range_type || 'multiplier',
                multiplier: parseFloat(r.multiplier) || 1,
                fixed_value: r.range_type === 'fixed' ? (parseInt(r.fixed_value, 10) ?? 0) : null,
            })),
        })).filter((vi) => vi.vendor_id);

        if (!isKogan && !isShopifyStore && form.api_token?.trim()) payload.api_token = form.api_token.trim();
        if (isKogan && koganAuth === 'token') {
            if (form.api_token?.trim()) payload.api_token = form.api_token.trim();
        }
        if (isKogan && koganAuth === 'json') {
            payload.kogan_sheet_id = form.kogan_sheet_id?.trim();
            payload.kogan_tab_name = form.kogan_tab_name?.trim();
            if (form.kogan_service_account_json?.trim()) payload.kogan_service_account_json = form.kogan_service_account_json;
        }
        if (showShopifyConnect) {
            Object.assign(payload, buildShopifyPayload(form));
        }
        return payload;
    };

    const validateStep1 = () => {
        const errs = [];
        if (!form.name?.trim()) errs.push('Store name is required');
        if (isLasoo) {
            const env = form.lasoo_environment || 'staging';
            if (env === 'production') {
                if (!form.lasoo_production_base_url?.trim() && !(store?.lasoo_production_base_url || '').trim()) {
                    errs.push('Lasoo production base URL is required when production is active');
                }
            } else if (!form.lasoo_staging_base_url?.trim()) {
                errs.push('Lasoo staging base URL is required');
            }
        }
        if (isBunnings) {
            const env = form.bunnings_environment || 'production';
            if (env === 'production') {
                if (!form.bunnings_production_base_url?.trim() && !(store?.bunnings_production_base_url || '').trim()) {
                    errs.push('Bunnings production base URL is required when production is active');
                }
            } else if (!form.bunnings_staging_base_url?.trim() && !(store?.bunnings_staging_base_url || '').trim()) {
                errs.push('Bunnings staging base URL is required when staging is active');
            }
        }
        if (isMydeal && (isManaged || mydealSetup === 'api')) {
            const env = form.mydeal_environment || 'sandbox';
            const prefix = env === 'production' ? 'mydeal_production' : 'mydeal_sandbox';
            const existingUrl = store?.[`${prefix}_base_url`] || '';
            if (!form[`${prefix}_base_url`]?.trim() && !existingUrl.trim()) {
                errs.push(`MyDeal ${env} API base URL is required`);
            }
        }
        if (showShopifyConnect) {
            errs.push(...validateShopifyFields(form, {
                requireSecrets: !store?.shopify_has_credentials,
            }));
        }
        if (isShopifyStore) {
            errs.push(...validateShopifyStoreFields(form, {
                requireSecrets: !store?.shopify_has_credentials,
            }));
        }
        return errs;
    };
    const validateStep2 = () => {
        const errs = [];
        if (vendorsOptional && !form.vendor_price_settings.some((vp) => vp.vendor_id)) return errs;
        if (!form.vendor_price_settings.some((vp) => vp.vendor_id)) errs.push('Add at least one vendor with price settings');
        form.vendor_price_settings.forEach((vp) => {
            if (!vp.vendor_id) return;
            const allDirect = (vp.range_margins || []).length > 0 && (vp.range_margins || []).every((r) => r.margin_type === 'direct');
            if (!allDirect) {
                if (vp.purchase_tax_percentage === '' || vp.purchase_tax_percentage == null) errs.push('Purchase tax % is required');
                if (vp.marketplace_fees_percentage === '' || vp.marketplace_fees_percentage == null) errs.push('Marketplace fees % is required');
                const pt = parseFloat(vp.purchase_tax_percentage);
                const mf = parseFloat(vp.marketplace_fees_percentage);
                if (!Number.isFinite(pt) || pt < 0) errs.push('Purchase tax % must be a non‑negative number.');
                if (!Number.isFinite(mf) || mf < 0) errs.push('Marketplace fees % must be a non‑negative number.');
            }
        });
        errs.push(...validateVendorPriceSettings(form.vendor_price_settings));
        return errs;
    };
    const validateStep3 = () => {
        const errs = [];
        if (vendorsOptional && !form.vendor_inventory_settings.some((vi) => vi.vendor_id) && !form.vendor_price_settings.some((vp) => vp.vendor_id)) {
            return errs;
        }
        if (!form.vendor_inventory_settings.some((vi) => vi.vendor_id)) errs.push('Add at least one vendor with inventory ranges');
        if (priceVendorsMissingInventory.length) {
            const labels = priceVendorsMissingInventory.map(
                (id) => vendors.find((v) => String(v.id) === id)?.name || id,
            );
            errs.push(
                `Every vendor on the Price step must also appear under Inventory. Add or restore: ${labels.join(', ')}`,
            );
        }
        return errs;
    };

    const validateStep4 = () => validateScheduleFields(form, { allowVendors: scheduleAllowVendors });

    const handleSubmit = () => {
        let errs = [];
        let fixStep = step;
        if (step === 1) errs = validateStep1();
        else if (step === 2) errs = validateStep2();
        else if (step === 3) errs = validateStep3();
        else if (step === 4) errs = validateStep4();
        else {
            // Saving from Auto Purchasing still checks Inventory and Auto Scheduling.
            errs = validateStep3();
            fixStep = 3;
            if (!errs.length) {
                errs = validateStep4();
                fixStep = 4;
            }
        }

        if (errs.length) {
            setError(errs.join('. '));
            // Show the step that needs fixing.
            if (fixStep !== step) setStep(fixStep);
            return;
        }
        if (step < maxStep) {
            setError('');
            if (step === 2) {
                const priceIds = form.vendor_price_settings.map((v) => v.vendor_id).filter(Boolean);
                const invIds = form.vendor_inventory_settings.map((v) => v.vendor_id).filter(Boolean);
                const toAdd = priceIds.filter((id) => !invIds.includes(id));
                if (toAdd.length > 0) {
                    setForm((f) => ({
                        ...f,
                        vendor_inventory_settings: [
                            ...f.vendor_inventory_settings,
                            ...toAdd.map((vid) => ({ vendor_id: vid, range_multipliers: [emptyInventoryRange()] })),
                        ],
                    }));
                }
            }
            setStep((s) => s + 1);
            return;
        }
        setLoading(true);
        setError('');
        updateStore(store.id, buildPayload())
            .then(() => {
                onSuccess();
                onClose();
            })
            .catch((err) => {
                const d = err.response?.data;
                let msg = d?.detail;
                if (!msg && typeof d === 'object' && d) {
                    const parts = Object.entries(d).flatMap(([k, v]) =>
                        (Array.isArray(v) ? v : [v]).map((x) => (typeof x === 'string' ? x : `${k}: ${JSON.stringify(x)}`))
                    );
                    msg = parts.length ? parts.join('. ') : null;
                }
                setError(msg || 'Failed to update settings');
            })
            .finally(() => setLoading(false));
    };

    if (!open || !store) return null;

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="fixed inset-0 bg-black/60 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
            <div className="relative w-full max-w-6xl max-h-[90vh] flex flex-col rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl" onClick={(e) => e.stopPropagation()} style={{ scrollbarWidth: 'none' }}>
                <div className="shrink-0 border-b border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-8 pt-5 pb-0">
                    <div className="flex items-start justify-between gap-4 mb-4">
                    <div>
                            <h2 className="text-xl font-semibold text-slate-900 dark:text-slate-100">Edit Store</h2>
                        <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
                            {store.name}
                            {isManaged ? ' · Managed store' : ''}
                        </p>
                    </div>
                    <button type="button" onClick={onClose} className="p-2 rounded-md hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-400 hover:text-slate-700 dark:hover:text-slate-200">
                        <X className="h-5 w-5" />
                    </button>
                    </div>
                    <div className="flex">
                        {[
                            { num: 1, label: 'Store' },
                            { num: 2, label: 'Price' },
                            { num: 3, label: 'Inventory' },
                            { num: 4, label: 'Auto Scheduling' },
                            { num: 5, label: 'Auto Purchasing' },
                        ].map((t) => (
                            <button
                                key={t.num}
                                type="button"
                                onClick={() => { setError(''); setStep(t.num); }}
                                className={`relative flex items-center gap-2 px-5 py-2.5 text-sm font-medium transition-colors
                                    ${step === t.num
                                        ? 'text-accent-600 dark:text-accent-400'
                                        : 'text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200'
                                    }`}
                            >
                                <span className={`flex items-center justify-center h-6 w-6 rounded-full text-xs font-semibold
                                    ${step === t.num
                                        ? 'bg-accent-600 text-white dark:bg-accent-500'
                                        : 'bg-slate-200 text-slate-600 dark:bg-slate-700 dark:text-slate-300'
                                    }`}>
                                    {t.num}
                                </span>
                                {t.label}
                                {step === t.num && (
                                    <span className="absolute bottom-0 left-0 right-0 h-0.5 bg-accent-600 dark:bg-accent-400 rounded-t" />
                                )}
                            </button>
                        ))}
                    </div>
                </div>
                <div className="flex-1 min-h-0 overflow-y-auto px-8 py-4 flex flex-col items-stretch" style={{ scrollbarWidth: 'thin', scrollbarColor: 'rgba(100,116,139,.35) transparent' }}>
                    {error && <p className="text-rose-600 dark:text-rose-400 text-sm mb-3 shrink-0">{error}</p>}

                    {/* Step 1: Store basics */}
                    {step === 1 && (
                        <div className="space-y-5">
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                                <div className="sm:col-span-2">
                                    <Input label="Store Name" autoComplete="off" placeholder={isMydeal ? 'e.g. TFS or P&P' : undefined} value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} required />
                                </div>
                                <div className="sm:col-span-2">
                                    {isLasoo ? (
                                        <LasooConnectionFields form={form} setForm={setForm} mode="edit" />
                                    ) : isBunnings ? (
                                        <BunningsConnectionFields form={form} setForm={setForm} mode="edit" />
                                    ) : isTemu ? (
                                        <TemuConnectionFields form={form} setForm={setForm} mode="edit" />
                                    ) : isShopifyStore ? (
                                        <div className="space-y-4">
                                            <ShopifyStoreFields
                                                form={form}
                                                setForm={setForm}
                                                mode="edit"
                                                storeId={store?.id}
                                                hasExistingCredentials={!!store?.shopify_has_credentials}
                                                managed={isManaged}
                                            />
                                            {store?.id && !isManaged && <ShopifyProductsPanel storeId={store.id} />}
                                            {isManaged && (
                                                <p className="text-xs text-slate-500 dark:text-slate-400">
                                                    Managed Shopify store: create and update products from Listings, and fetch
                                                    orders on the Orders page. The app needs read_orders and
                                                    write_merchant_managed_fulfillment_orders, and Protected customer data for
                                                    buyer names and addresses.
                                                </p>
                                            )}
                                        </div>
                                    ) : isMydeal ? (
                                        <MydealSetupFields
                                            setupMethod={isManaged ? 'api' : mydealSetup}
                                            onSetupMethodChange={(v) => setForm((f) => ({ ...f, mydeal_setup_method: v }))}
                                            storeId={store?.id}
                                            onOpenUpload={() => setMydealUploadOpen(true)}
                                            form={form}
                                            setForm={setForm}
                                            mode="edit"
                                            forceApi={isManaged}
                                        />
                                    ) : !isKogan ? (
                                        <>
                                            <Input
                                                label={credentialsLabel}
                                                type="password"
                                                autoComplete="new-password"
                                                placeholder={credentialsPlaceholder}
                                                value={form.api_token}
                                                onChange={(e) => setForm((f) => ({ ...f, api_token: e.target.value }))}
                                            />
                                            <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
                                                {isSears
                                                    ? 'Leave empty to keep current credentials. Required for connection: seller_id, email, secret_key. location_id is optional for connection but required for inventory sync.'
                                                    : isWalmart
                                                        ? 'Leave empty to keep the current credentials. If you paste new JSON, it must include all required keys and will be verified with the marketplace.'
                                                        : isEtsy
                                                            ? 'Leave empty to keep current credentials. New JSON must include api_key (keystring:shared_secret) and access_token and/or refresh_token. Optional: shop_id.'
                                                            : 'Leave empty to keep the existing token unchanged.'}
                                            </p>
                                        </>
                                    ) : (
                                        <div className="space-y-3">
                                            <Select
                                                label="Kogan connection method"
                                                value={koganAuth}
                                                onChange={(e) => setForm((f) => ({ ...f, kogan_auth_method: e.target.value }))}
                                                options={[
                                                    { value: 'json', label: 'Google Sheet JSON (supported)' },
                                                    { value: 'token', label: 'API token (coming soon)' },
                                                ]}
                                            />
                                            {koganAuth === 'token' && (
                                                <div className="rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 px-4 py-3 text-sm text-amber-800 dark:text-amber-300">
                                                    API token integration is not active yet. Use Google Sheet JSON for syncing. You can still store a token here for later.
                                                </div>
                                            )}
                                            {koganAuth === 'token' ? (
                                                <Input
                                                    label="Kogan API token"
                                                    type="password"
                                                    autoComplete="new-password"
                                                    placeholder="Leave blank to keep unchanged"
                                                    value={form.api_token}
                                                    onChange={(e) => setForm((f) => ({ ...f, api_token: e.target.value }))}
                                                />
                                            ) : null}
                                            {koganAuth === 'json' ? (
                                                <>
                                            <Input
                                                label="Google Spreadsheet ID"
                                                value={form.kogan_sheet_id}
                                                onChange={(e) => setForm((f) => ({ ...f, kogan_sheet_id: e.target.value }))}
                                                required
                                            />
                                            <Input
                                                label="Google Sheet Tab Name"
                                                value={form.kogan_tab_name}
                                                onChange={(e) => setForm((f) => ({ ...f, kogan_tab_name: e.target.value }))}
                                                required
                                            />
                                            <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 p-3 space-y-2">
                                                <div className="space-y-2">
                                                    <div className="text-sm font-medium text-slate-900 dark:text-slate-100">
                                                        Service Account JSON
                                                    </div>
                                                        <FileDropzone
                                                            accept=".json,application/json"
                                                            prompt="Drag the service account JSON here, or click to browse"
                                                            onChange={(e) => {
                                                            const file = e.target.files?.[0];
                                                            if (!file) return;
                                                            const reader = new FileReader();
                                                            reader.onload = () => {
                                                                const txt = String(reader.result || '');
                                                                setForm((f) => ({ ...f, kogan_service_account_json: txt }));
                                                            };
                                                            reader.readAsText(file);
                                                        }}
                                                        />
                                                    </div>
                                                <textarea
                                                    value={form.kogan_service_account_json}
                                                    onChange={(e) => setForm((f) => ({ ...f, kogan_service_account_json: e.target.value }))}
                                                    placeholder="Paste a new downloaded service account JSON here (optional)"
                                                    rows={6}
                                                    className="w-full rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-900 px-3 py-2 text-xs font-mono text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:border-accent-500 focus:ring-1 focus:ring-accent-500 outline-hidden"
                                                />
                                                <p className="text-xs text-slate-500 dark:text-slate-400">
                                                    Leave JSON empty to keep the existing key unchanged. The sheet must be shared with the key&apos;s <span className="font-mono">client_email</span>.
                                                </p>
                                            </div>
                                                </>
                                            ) : null}
                                        </div>
                                    )}
                                </div>
                            </div>

                            {showShopifyConnect && (
                                <ShopifyConnectFields
                                    form={form}
                                    setForm={setForm}
                                    mode="edit"
                                    hasExistingCredentials={!!store?.shopify_has_credentials}
                                />
                            )}
                        </div>
                    )}

                    {/* Step 4: Auto Scheduling */}
                    {step === 4 && (
                        <AutoSchedulingStep
                            form={form}
                            setForm={setForm}
                            timezoneOptions={regionTimezones}
                            vendorOptions={scheduleVendorOptions}
                            allowVendors={scheduleAllowVendors}
                            storeActive={store?.is_active !== false}
                            store={store}
                        />
                    )}

                    {/* Step 2: Price */}
                    {step === 2 && (
                        <div className="space-y-3 w-full">
                            <div className="rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50/80 dark:bg-slate-800/40 p-4 space-y-3">
                                <p className="text-sm text-slate-600 dark:text-slate-300">Add at least one vendor with price rules.</p>
                                <div className="flex flex-col sm:flex-row gap-3 sm:items-end">
                                    <div className="flex-1 min-w-0">
                            <Select
                                            label="Vendor to add"
                                placeholder="Select vendor to add"
                                value={selectedVendorPrice}
                                onChange={(e) => { const vid = e.target.value; if (vid) addVendorPrice(vid); }}
                                options={[
                                    { value: '', label: 'Select vendor to add' },
                                    ...(vendors.filter((v) => !usedPriceVendorIds.includes(v.id)).length > 0 ? [{ value: '__all__', label: 'All vendors' }] : []),
                                    ...vendors.filter((v) => !usedPriceVendorIds.includes(v.id)).map((v) => ({ value: v.id, label: v.name })),
                                ]}
                            />
                                    </div>
                                    <Button type="button" variant="secondary" size="sm" className="shrink-0 sm:mb-0.5" onClick={() => addVendorPrice()}>
                                        <Plus className="h-4 w-4 mr-1.5 inline" aria-hidden /> Add vendor
                                    </Button>
                                </div>
                            </div>
                            {form.vendor_price_settings.map((vp, i) => (
                                <div key={i} className="rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 p-4 space-y-3">
                                    <div className="flex flex-col sm:flex-row sm:items-end gap-3 pb-3 border-b border-slate-200 dark:border-slate-600">
                                        <div className="flex-1 min-w-0">
                                        <Select
                                                label="Vendor"
                                            value={vp.vendor_id || ''}
                                            onChange={(e) => updateVendorPrice(i, 'vendor_id', e.target.value)}
                                            options={[{ value: '', label: 'Select vendor' }, ...vendors.map((v) => ({ value: String(v.id), label: v.name }))]}
                                                className="w-full max-w-md"
                                            />
                                        </div>
                                        <Button
                                            type="button"
                                            variant="secondary"
                                            size="sm"
                                            className="shrink-0"
                                            onClick={() => duplicateVendorPrice(i)}
                                            title="Clone these margin settings for a different vendor"
                                        >
                                            <Copy className="h-4 w-4 mr-1.5 inline" aria-hidden /> Duplicate
                                        </Button>
                                        <Button type="button" variant="danger" size="sm" className="shrink-0" onClick={() => removeVendorPrice(i)}>
                                            <Trash2 className="h-4 w-4 mr-1.5 inline" aria-hidden /> Delete vendor
                                        </Button>
                                    </div>
                                    {(() => {
                                        const allDirect = (vp.range_margins || []).length > 0 && (vp.range_margins || []).every((r) => r.margin_type === 'direct');
                                        return (
                                            <>
                                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                                                <Input label="Purchase Tax (%)" type="number" min={0} step="0.01" value={allDirect ? 0 : vp.purchase_tax_percentage} disabled={allDirect} onChange={(e) => { const v = e.target.value; if (v === '') { updateVendorPrice(i, 'purchase_tax_percentage', ''); return; } const n = parseFloat(v); updateVendorPrice(i, 'purchase_tax_percentage', Number.isFinite(n) ? Math.max(0, n) : ''); }} />
                                                <Input label="Marketplace Fees (%)" type="number" min={0} step="0.01" value={allDirect ? 0 : vp.marketplace_fees_percentage} disabled={allDirect} onChange={(e) => { const v = e.target.value; if (v === '') { updateVendorPrice(i, 'marketplace_fees_percentage', ''); return; } const n = parseFloat(v); updateVendorPrice(i, 'marketplace_fees_percentage', Number.isFinite(n) ? Math.max(0, n) : ''); }} />
                                            </div>
                                            {showRrpDiscount && (
                                                <Input
                                                    label="RRP discount (%)"
                                                    type="number"
                                                    min={0}
                                                    max={99.99}
                                                    step="0.01"
                                                    value={vp.mydeal_rrp_margin_percentage ?? ''}
                                                    onChange={(e) => {
                                                        const v = e.target.value;
                                                        if (v === '') { updateVendorPrice(i, 'mydeal_rrp_margin_percentage', ''); return; }
                                                        const n = parseFloat(v);
                                                        updateVendorPrice(i, 'mydeal_rrp_margin_percentage', Number.isFinite(n) ? Math.max(0, n) : '');
                                                    }}
                                                />
                                            )}
                                            {isKogan && (
                                                <Input
                                                    label="Price margin (%)"
                                                    type="number"
                                                    min={0}
                                                    max={99.99}
                                                    step="0.01"
                                                    value={vp.kogan_price_margin_percentage ?? ''}
                                                    onChange={(e) => {
                                                        const v = e.target.value;
                                                        if (v === '') { updateVendorPrice(i, 'kogan_price_margin_percentage', ''); return; }
                                                        const n = parseFloat(v);
                                                        updateVendorPrice(i, 'kogan_price_margin_percentage', Number.isFinite(n) ? Math.max(0, n) : '');
                                                    }}
                                                />
                                            )}
                                            <label className="flex items-center gap-2.5 cursor-pointer select-none">
                                                <input
                                                    type="checkbox"
                                                    checked={(vp.rounding_option || 'none') === 'nearest_99'}
                                                    onChange={(e) => updateVendorPrice(i, 'rounding_option', e.target.checked ? 'nearest_99' : 'none')}
                                                    className="h-4 w-4 rounded border-slate-300 dark:border-slate-600 text-accent-600 focus:ring-accent-500"
                                                />
                                                <span className="text-sm text-slate-700 dark:text-slate-300">Round final price to .99</span>
                                                <span className="text-xs text-slate-400 dark:text-slate-500">(e.g. $56.66 → $56.99)</span>
                                            </label>
                                            <label className="flex flex-col gap-1 cursor-pointer select-none sm:flex-row sm:items-start sm:gap-3">
                                                <input
                                                    type="checkbox"
                                                    checked={!!vp.continuous_update}
                                                    onChange={(e) => updateVendorPrice(i, 'continuous_update', e.target.checked)}
                                                    className="mt-0.5 h-4 w-4 shrink-0 rounded border-slate-300 dark:border-slate-600 text-accent-600 focus:ring-accent-500"
                                                />
                                                <span>
                                                    <span className="text-sm text-slate-700 dark:text-slate-300">Continuous update</span>
                                                    <span className="block text-xs text-slate-500 dark:text-slate-400">
                                                        Push when vendor price/stock changes. Off = push every scheduled run after scrape.
                                                    </span>
                                                </span>
                                            </label>
                                            </>
                                        );
                                    })()}
                                    <div>
                                        <div className="text-sm font-medium text-slate-700 dark:text-slate-300">Price ranges</div>
                                        <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                                            Each tier&apos;s &quot;From&quot; must match the previous &quot;To&quot;. Non-final &quot;To&quot; is exclusive (boundary applies to the next tier). Last &quot;To&quot; must be 999999999.
                                        </p>
                                    </div>
                                    <div className="space-y-3">
                                    {(vp.range_margins || []).map((r, ri) => (
                                            <div key={ri} className="rounded-lg border border-slate-200 dark:border-slate-600 bg-white/50 dark:bg-slate-900/40 p-3 space-y-3">
                                                <div className="grid grid-cols-2 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                                                    <Input label="From" type="number" min={0} step="0.01" value={r.from_value} onChange={(e) => { const v = e.target.value; if (v === '') { updatePriceRange(i, ri, 'from_value', ''); return; } updatePriceRange(i, ri, 'from_value', Math.max(0, parseFloat(v) || 0)); }} />
                                                    <Input label="To" placeholder="999999999" type="number" min={0} step="0.01" value={r.to_value ?? ''} onChange={(e) => { const v = e.target.value; if (v === '') { updatePriceRange(i, ri, 'to_value', ''); return; } updatePriceRange(i, ri, 'to_value', Math.max(0, parseFloat(v) || 0)); }} />
                                                    <Select
                                                        label="Margin type"
                                                        value={r.margin_type || 'percentage'}
                                                        onChange={(e) => updatePriceRange(i, ri, 'margin_type', e.target.value)}
                                                        options={[{ value: 'percentage', label: 'Percentage' }, { value: 'fixed', label: 'Fixed' }, { value: 'direct', label: 'Direct' }]}
                                                        className="min-w-0"
                                                    />
                                                    <Input
                                                        label={r.margin_type === 'fixed' ? 'Amount ($)' : r.margin_type === 'direct' ? 'Multiplier (×)' : 'Margin (%)'}
                                                        type="number"
                                                        min={0}
                                                        step="0.01"
                                                        value={r.margin_percentage}
                                                        onChange={(e) => { const v = e.target.value; if (v === '') { updatePriceRange(i, ri, 'margin_percentage', ''); return; } const n = parseFloat(v); updatePriceRange(i, ri, 'margin_percentage', Number.isFinite(n) ? Math.max(0, n) : 0); }}
                                                    />
                                                </div>
                                                <div className="flex flex-wrap gap-2">
                                                    <Button type="button" variant="secondary" size="sm" onClick={() => addPriceRange(i)}>
                                                        <Plus className="h-4 w-4 mr-1.5 inline" aria-hidden /> Add tier
                                                    </Button>
                                                    {(vp.range_margins?.length || 0) > 1 && (
                                                        <Button type="button" variant="danger" size="sm" onClick={() => removePriceRange(i, ri)}>
                                                            <Trash2 className="h-4 w-4 mr-1.5 inline" aria-hidden /> Delete tier
                                                        </Button>
                                                    )}
                                                </div>
                                        </div>
                                    ))}
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}

                    {/* Step 3: Inventory */}
                    {step === 3 && (
                        <div className="space-y-3 w-full">
                            {priceVendorsMissingInventory.length > 0 && (
                                <div className="rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50/90 dark:bg-amber-950/40 px-4 py-3 text-sm text-amber-900 dark:text-amber-100">
                                    <span className="font-medium">Price vendors need inventory: </span>
                                    {priceVendorsMissingInventory.map((id) => vendors.find((v) => String(v.id) === id)?.name || id).join(', ')}
                                    . Add each one below (or go back to Price and remove unused vendors).
                                </div>
                            )}
                            <div className="rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50/80 dark:bg-slate-800/40 p-4 space-y-3">
                                <p className="text-sm text-slate-600 dark:text-slate-300">Add at least one vendor with inventory ranges. Default range: 0 – 999999999.</p>
                                <div className="flex flex-col sm:flex-row gap-3 sm:items-end">
                                    <div className="flex-1 min-w-0">
                            <Select
                                            label="Vendor to add"
                                placeholder="Select vendor to add"
                                value={selectedVendorInventory}
                                onChange={(e) => { const vid = e.target.value; if (vid) addVendorInventory(vid); }}
                                options={[
                                    { value: '', label: 'Select vendor to add' },
                                    ...(vendors.filter((v) => !usedInventoryVendorIds.includes(v.id)).length > 0 ? [{ value: '__all__', label: 'All vendors' }] : []),
                                    ...vendors.filter((v) => !usedInventoryVendorIds.includes(v.id)).map((v) => ({ value: v.id, label: v.name })),
                                ]}
                            />
                                    </div>
                                    <Button type="button" variant="secondary" size="sm" className="shrink-0 sm:mb-0.5" onClick={() => addVendorInventory()}>
                                        <Plus className="h-4 w-4 mr-1.5 inline" aria-hidden /> Add vendor
                                    </Button>
                                </div>
                            </div>
                            {form.vendor_inventory_settings.map((vi, i) => (
                                <div key={i} className="rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 p-4 space-y-3">
                                    <div className="flex flex-col sm:flex-row sm:items-end gap-3 pb-3 border-b border-slate-200 dark:border-slate-600">
                                        <div className="flex-1 min-w-0">
                                        <Select
                                                label="Vendor"
                                            value={vi.vendor_id || ''}
                                            onChange={(e) => updateVendorInventory(i, 'vendor_id', e.target.value)}
                                            options={[{ value: '', label: 'Select vendor' }, ...vendors.map((v) => ({ value: String(v.id), label: v.name }))]}
                                                className="w-full max-w-md"
                                        />
                                        </div>
                                        <Button
                                            type="button"
                                            variant="secondary"
                                            size="sm"
                                            className="shrink-0"
                                            onClick={() => duplicateVendorInventory(i)}
                                            title="Clone these inventory ranges for another vendor"
                                        >
                                            <Copy className="h-4 w-4 mr-1.5 inline" aria-hidden /> Duplicate
                                        </Button>
                                        <Button type="button" variant="danger" size="sm" className="shrink-0" onClick={() => removeVendorInventory(i)}>
                                            <Trash2 className="h-4 w-4 mr-1.5 inline" aria-hidden /> Delete vendor
                                        </Button>
                                    </div>
                                    {(() => {
                                        const selected = vendors.find((v) => String(v.id) === String(vi.vendor_id));
                                        const fileKind = inventoryFileKind(selected);
                                        if (!fileKind) return null;
                                        return (
                                        <NoraInventoryUploadField
                                            kind={fileKind}
                                            vendorId={vi.vendor_id}
                                            storeId={store?.id}
                                            fileName={vi.nora_inventory_file_name || ''}
                                            uploadedAt={vi.nora_inventory_uploaded_at}
                                            onUploaded={(data) => {
                                                setForm((f) => {
                                                    const next = [...f.vendor_inventory_settings];
                                                    next[i] = {
                                                        ...next[i],
                                                        nora_inventory_file_name: data?.file_name || next[i].nora_inventory_file_name,
                                                        has_nora_inventory_file: true,
                                                        nora_inventory_uploaded_at: data?.uploaded_at || new Date().toISOString(),
                                                    };
                                                    return { ...f, vendor_inventory_settings: next };
                                                });
                                            }}
                                            onError={(msg) => setError(msg)}
                                        />
                                        );
                                    })()}
                                    <div className="text-sm font-medium text-slate-700 dark:text-slate-300">Inventory ranges</div>
                                    <div className="space-y-3">
                                    {(vi.range_multipliers || []).map((r, ri) => (
                                            <div key={ri} className="rounded-lg border border-slate-200 dark:border-slate-600 bg-white/50 dark:bg-slate-900/40 p-3 space-y-3">
                                                <div className="grid grid-cols-2 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                                                    <Input label="From" type="number" value={r.from_value} onChange={(e) => updateInventoryRange(i, ri, 'from_value', Math.max(0, parseFloat(e.target.value) || 0))} />
                                                    <Input label="To" placeholder="999999999" type="number" value={r.to_value ?? ''} onChange={(e) => { const v = e.target.value; updateInventoryRange(i, ri, 'to_value', v === '' ? '' : Math.max(0, parseFloat(v) || 0)); }} />
                                                    <Select label="Type" value={r.range_type ?? 'multiplier'} onChange={(e) => updateInventoryRange(i, ri, 'range_type', e.target.value)} options={[{ value: 'multiplier', label: 'Multiplier' }, { value: 'fixed', label: 'Fixed' }]} className="min-w-0" />
                                            {r.range_type === 'fixed' ? (
                                                        <Input label="Fixed" type="number" min={0} value={r.fixed_value ?? ''} onChange={(e) => updateInventoryRange(i, ri, 'fixed_value', e.target.value)} />
                                                    ) : (
                                                        <Input label="Multiplier" type="number" step="0.01" value={r.multiplier} onChange={(e) => updateInventoryRange(i, ri, 'multiplier', e.target.value)} />
                                                    )}
                                                </div>
                                                <div className="flex flex-wrap gap-2">
                                                    <Button type="button" variant="secondary" size="sm" onClick={() => addInventoryRange(i)}>
                                                        <Plus className="h-4 w-4 mr-1.5 inline" aria-hidden /> Add range
                                                    </Button>
                                                    {(vi.range_multipliers?.length || 0) > 1 && (
                                                        <Button type="button" variant="danger" size="sm" onClick={() => removeInventoryRange(i, ri)}>
                                                            <Trash2 className="h-4 w-4 mr-1.5 inline" aria-hidden /> Delete range
                                                        </Button>
                                                    )}
                                                </div>
                                        </div>
                                    ))}
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}
                    {step === 5 && (
                        <AutoPurchasingStep
                            region={form.region}
                            rows={form.auto_buy_vendors}
                            onRowsChange={(rows) => setForm((f) => ({ ...f, auto_buy_vendors: rows }))}
                            storeId={store?.auto_buy_vendor ? store?.id : null}
                        />
                    )}
                </div>
                <div className="shrink-0 flex justify-between items-center border-t border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-8 py-5">
                    <Button variant="ghost" onClick={() => setStep((s) => s - 1)} disabled={step === 1}>Back</Button>
                    <Button
                        variant="primary"
                        onClick={handleSubmit}
                        disabled={
                            loading
                            || (!vendorsOptional && step === 2 && !form.vendor_price_settings.some((vp) => vp.vendor_id))
                            || (!vendorsOptional && step === 3 && (
                                !form.vendor_inventory_settings.some((vi) => vi.vendor_id)
                                || priceVendorsMissingInventory.length > 0
                            ))
                            || (vendorsOptional && step === 3 && priceVendorsMissingInventory.length > 0)
                        }
                    >
                        {loading ? 'Saving…' : step < maxStep ? 'Continue' : 'Save Settings'}
                    </Button>
                </div>
            </div>
            <MydealUploadModal
                open={mydealUploadOpen && !!store?.id}
                storeId={store?.id}
                onClose={() => setMydealUploadOpen(false)}
                onComplete={() => setMydealUploadOpen(false)}
            />
        </div>
    );
}
