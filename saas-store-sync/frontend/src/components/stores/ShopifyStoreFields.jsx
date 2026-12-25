import { useState } from 'react';
import Button from '../ui/Button';
import Input from '../ui/Input';
import Select from '../ui/Select';
import { shopifyCheck, testShopifyConnection } from '../../services/storeService';

/**
 * Connection fields for a Shopify store (marketplace "Shopify"): the shop itself is
 * the marketplace. Price and stock go to one Shopify location.
 */

export function validateShopifyStoreFields(form, { requireSecrets = true } = {}) {
    const errs = [];
    const domain = (form.shopify_shop_domain || '').trim().toLowerCase();
    if (!domain || !domain.includes('.myshopify.com')) {
        errs.push('Shopify shop domain must be the .myshopify.com address (not the public website)');
    }
    if (requireSecrets) {
        if (!(form.shopify_client_id || '').trim()) errs.push('Shopify Client ID is required');
        if (!(form.shopify_client_secret || '').trim()) errs.push('Shopify Client secret is required');
    }
    return errs;
}

/** On edit pass the saved store: unchanged domain/location are left out, so a plain
 *  settings save does not re-test the Shopify connection. */
export function buildShopifyStorePayload(form, original = null) {
    const payload = {};
    const domain = (form.shopify_shop_domain || '').trim();
    const location = (form.shopify_location_id || '').trim();
    if (!original || domain !== (original.shopify_shop_domain || '').trim()) payload.shopify_shop_domain = domain;
    if (!original || location !== (original.shopify_location_id || '').trim()) payload.shopify_location_id = location;
    if ((form.shopify_client_id || '').trim()) payload.shopify_client_id = form.shopify_client_id.trim();
    if ((form.shopify_client_secret || '').trim()) payload.shopify_client_secret = form.shopify_client_secret.trim();
    return payload;
}

export default function ShopifyStoreFields({
    form,
    setForm,
    mode = 'create',
    storeId = null,
    hasExistingCredentials = false,
    managed = null,
}) {
    const isManaged = managed ?? (form.management_mode === 'full_store');
    const [testing, setTesting] = useState(false);
    const [result, setResult] = useState(null);
    const [locations, setLocations] = useState([]);
    const keepSaved = mode === 'edit' && hasExistingCredentials;

    const runTest = async () => {
        setTesting(true);
        setResult(null);
        const typedSecrets = (form.shopify_client_id || '').trim() && (form.shopify_client_secret || '').trim();
        try {
            let res;
            if (typedSecrets || !storeId) {
                res = await testShopifyConnection({
                    shopify_shop_domain: form.shopify_shop_domain,
                    shopify_client_id: form.shopify_client_id,
                    shopify_client_secret: form.shopify_client_secret,
                    shopify_location_id: form.shopify_location_id,
                    management_mode: isManaged ? 'full_store' : 'inventory_only',
                });
            } else {
                res = await shopifyCheck(storeId);
            }
            const data = res.data || {};
            setLocations(data.locations || []);
            if ((data.locations || []).length === 1 && !(form.shopify_location_id || '').trim()) {
                setForm((f) => ({ ...f, shopify_location_id: data.locations[0].id }));
            }
            setResult({ ok: !!data.valid, message: data.message || (data.valid ? 'Connected.' : 'Connection failed.') });
        } catch (err) {
            const data = err.response?.data || {};
            setLocations(data.locations || []);
            setResult({ ok: false, message: data.message || data.detail || err.message || 'Connection failed.' });
        } finally {
            setTesting(false);
        }
    };

    const locationValue = (form.shopify_location_id || '').trim();
    const locationOptions = [
        { value: '', label: locations.length ? 'Choose a location' : 'Test connection to list locations' },
        ...locations.map((loc) => ({ value: loc.id, label: `${loc.name} (${loc.id})` })),
    ];
    if (locationValue && !locations.some((loc) => loc.id === locationValue)) {
        locationOptions.push({ value: locationValue, label: `Saved location (${locationValue})` });
    }

    return (
        <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50/80 dark:bg-slate-800/40 p-4 space-y-3">
            <div>
                <p className="text-sm font-medium text-slate-800 dark:text-slate-100">Shopify connection</p>
                <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                    Use the app from the Shopify Dev Dashboard (Settings shows the Client ID and secret).
                    The app needs these permissions: write_products, write_inventory, read_locations
                    {isManaged
                        ? ', read_orders, write_merchant_managed_fulfillment_orders (and Protected customer data for buyer names and addresses).'
                        : '.'}
                </p>
            </div>
            <Input
                label="Shopify shop domain"
                placeholder="your-store.myshopify.com"
                value={form.shopify_shop_domain}
                onChange={(e) => setForm((f) => ({ ...f, shopify_shop_domain: e.target.value }))}
                required
            />
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <Input
                    label="Client ID"
                    placeholder={keepSaved ? 'Leave blank to keep current' : 'From Dev Dashboard Settings'}
                    value={form.shopify_client_id}
                    onChange={(e) => setForm((f) => ({ ...f, shopify_client_id: e.target.value }))}
                    required={!keepSaved}
                />
                <Input
                    label="Client secret"
                    type="password"
                    autoComplete="new-password"
                    placeholder={keepSaved ? 'Leave blank to keep current' : 'From Dev Dashboard Settings'}
                    value={form.shopify_client_secret}
                    onChange={(e) => setForm((f) => ({ ...f, shopify_client_secret: e.target.value }))}
                    required={!keepSaved}
                />
            </div>
            <Select
                label="Stock location"
                value={locationValue}
                onChange={(e) => setForm((f) => ({ ...f, shopify_location_id: e.target.value }))}
                options={locationOptions}
            />
            <p className="text-xs text-slate-500 dark:text-slate-400">
                Stock is set at this location only. A shop with one location gets it picked automatically.
            </p>
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                <Button type="button" variant="secondary" onClick={runTest} disabled={testing}>
                    {testing ? 'Testing…' : 'Test connection'}
                </Button>
                {result && (
                    <p className={`text-sm ${result.ok ? 'text-emerald-600 dark:text-emerald-400' : 'text-red-600 dark:text-red-400'}`}>
                        {result.message}
                    </p>
                )}
            </div>
        </div>
    );
}
