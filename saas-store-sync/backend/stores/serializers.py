from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from decimal import Decimal

from django.db import IntegrityError

from stores.models import (
    PurchaseAccount,
    Store,
    StorePriceRange, StoreVendorPriceSettings, StorePriceRangeMargin,
    StoreVendorInventorySettings, StoreInventoryRangeMultiplier,
)


class StoreVendorPriceSettingsReadSerializer(serializers.ModelSerializer):
    vendor_code = serializers.CharField(source='vendor.code', read_only=True)
    vendor_name = serializers.CharField(source='vendor.name', read_only=True)
    range_margins = serializers.SerializerMethodField()

    class Meta:
        model = StoreVendorPriceSettings
        fields = [
            'id', 'vendor', 'vendor_code', 'vendor_name',
            'purchase_tax_percentage', 'marketplace_fees_percentage',
            'mydeal_rrp_margin_percentage',
            'kogan_price_margin_percentage',
            'multiplier', 'optional_fee', 'rounding_option', 'continuous_update',
            'range_margins',
        ]

    def get_range_margins(self, obj):
        return [
            {
                'id': str(m.id),
                'from_value': float(m.price_range.from_value),
                'to_value': float(m.price_range.to_value) if m.price_range.to_value is not None else None,
                'margin_type': getattr(m, 'margin_type', 'percentage') or 'percentage',
                'margin_percentage': float(m.margin_percentage),
            }
            for m in obj.range_margins.select_related('price_range').all()
        ]


class StoreVendorInventorySettingsReadSerializer(serializers.ModelSerializer):
    vendor_code = serializers.CharField(source='vendor.code', read_only=True)
    vendor_name = serializers.CharField(source='vendor.name', read_only=True)
    range_multipliers = serializers.SerializerMethodField()
    nora_inventory_file_name = serializers.SerializerMethodField()
    has_nora_inventory_file = serializers.SerializerMethodField()

    class Meta:
        model = StoreVendorInventorySettings
        fields = [
            'id', 'vendor', 'vendor_code', 'vendor_name',
            'rule_type', 'default_multiplier', 'default_value', 'zero_if_low',
            'range_multipliers',
            'nora_inventory_file_name', 'has_nora_inventory_file',
            'nora_inventory_uploaded_at',
        ]

    def get_range_multipliers(self, obj):
        return [
            {
                'id': str(r.id),
                'from_value': float(r.from_value),
                'to_value': float(r.to_value) if r.to_value is not None else None,
                'range_type': getattr(r, 'range_type', 'multiplier') or 'multiplier',
                'multiplier': float(r.multiplier),
                'fixed_value': r.fixed_value,
            }
            for r in obj.range_multipliers.all()
        ]

    def get_nora_inventory_file_name(self, obj):
        return (obj.nora_inventory_original_name or '').strip() or (
            obj.nora_inventory_file.name.rsplit('/', 1)[-1] if obj.nora_inventory_file else ''
        )

    def get_has_nora_inventory_file(self, obj):
        return bool(obj.nora_inventory_file)


class SyncScheduleInlineSerializer(serializers.Serializer):
    """Lightweight serializer for embedding schedule in store responses and accepting it on create."""
    enabled = serializers.BooleanField(default=False)
    schedule_type = serializers.ChoiceField(choices=[('crontab', 'Crontab'), ('interval', 'Interval')], default='crontab')
    crontab_hour = serializers.CharField(default='10', required=False)
    crontab_minute = serializers.CharField(default='0', required=False)
    crontab_day_of_week = serializers.CharField(default='*', required=False)
    interval_seconds = serializers.IntegerField(default=None, required=False, allow_null=True)
    timezone = serializers.CharField(default='UTC', required=False)


class StoreSerializer(serializers.ModelSerializer):
    marketplace_id = serializers.UUIDField(source='marketplace.id', read_only=True, allow_null=True)
    marketplace_name = serializers.CharField(source='marketplace.name', read_only=True, allow_null=True)
    marketplace_code = serializers.CharField(source='marketplace.code', read_only=True, allow_null=True)
    vendor_price_settings = StoreVendorPriceSettingsReadSerializer(many=True, read_only=True)
    vendor_inventory_settings = StoreVendorInventorySettingsReadSerializer(many=True, read_only=True)
    sync_schedule = serializers.SerializerMethodField()
    vendor_schedules = serializers.SerializerMethodField()
    auto_scrape = serializers.SerializerMethodField()
    shopify_connected = serializers.SerializerMethodField()
    shopify_has_credentials = serializers.SerializerMethodField()
    temu_connected = serializers.SerializerMethodField()
    auto_buy_account = serializers.PrimaryKeyRelatedField(
        queryset=PurchaseAccount.objects.all(), required=False, allow_null=True,
    )
    auto_buy_account_new = serializers.DictField(required=False, write_only=True)
    auto_buy_account_detail = serializers.SerializerMethodField()
    # Several vendors per store: [{vendor, account (id or null), account_new {chrome_profile, email}}].
    auto_buy_vendors = serializers.ListField(child=serializers.DictField(), required=False, write_only=True)

    class Meta:
        model = Store
        fields = [
            'id', 'name', 'region', 'management_mode', 'api_token', 'marketplace', 'marketplace_id', 'marketplace_name',
            'marketplace_code',
            'auto_buy_vendor', 'auto_buy_account', 'auto_buy_account_new', 'auto_buy_account_detail',
            'auto_buy_vendors',
            'kogan_service_account_json', 'kogan_sheet_id', 'kogan_tab_name',
            'kogan_sku_column', 'kogan_stock_column', 'kogan_price_column', 'kogan_rrp_column', 'kogan_first_price_column',
            'mydeal_setup_method',
            'mydeal_environment',
            'mydeal_sandbox_base_url', 'mydeal_production_base_url',
            'mydeal_sandbox_client_id', 'mydeal_sandbox_client_secret',
            'mydeal_sandbox_seller_id', 'mydeal_sandbox_seller_token',
            'mydeal_production_client_id', 'mydeal_production_client_secret',
            'mydeal_production_seller_id', 'mydeal_production_seller_token',
            'lasoo_environment', 'lasoo_staging_base_url', 'lasoo_production_base_url',
            'lasoo_staging_auth_key', 'lasoo_production_auth_key',
            'bunnings_environment', 'bunnings_staging_base_url', 'bunnings_production_base_url',
            'bunnings_staging_shop_key', 'bunnings_production_shop_key',
            'temu_region', 'temu_base_url', 'temu_mall_id',
            'temu_app_key', 'temu_app_secret', 'temu_access_token',
            'temu_connected',
            'shopify_enabled', 'shopify_shop_domain', 'shopify_location_id',
            'shopify_client_id', 'shopify_client_secret',
            'shopify_connected', 'shopify_has_credentials',
            'connection_status', 'last_validated_at',
            'is_active', 'created_at', 'updated_at',
            'vendor_price_settings', 'vendor_inventory_settings',
            'sync_schedule', 'auto_scrape', 'vendor_schedules',
        ]
        extra_kwargs = {
            # Keep token hidden in responses; accept blank/missing at serializer layer.
            # Non-Kogan marketplaces are validated explicitly in create().
            'api_token': {'write_only': True, 'required': False, 'allow_blank': True},
            'kogan_service_account_json': {'write_only': True},
            'lasoo_staging_auth_key': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'lasoo_production_auth_key': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'bunnings_staging_shop_key': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'bunnings_production_shop_key': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'temu_app_key': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'temu_app_secret': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'temu_access_token': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'temu_mall_id': {'required': False, 'allow_blank': True},
            'shopify_client_id': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'shopify_client_secret': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'mydeal_sandbox_client_id': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'mydeal_sandbox_client_secret': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'mydeal_sandbox_seller_id': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'mydeal_sandbox_seller_token': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'mydeal_production_client_id': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'mydeal_production_client_secret': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'mydeal_production_seller_id': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'mydeal_production_seller_token': {'write_only': True, 'required': False, 'allow_blank': True, 'allow_null': True},
            'marketplace': {'allow_null': True},
            'connection_status': {'read_only': True},
            'last_validated_at': {'read_only': True},
        }

    def validate(self, attrs):
        """Auto buying vendor must be one offered for the store's Region (blank clears it)."""
        attrs = super().validate(attrs)
        if 'auto_buy_vendor' in attrs or 'region' in attrs:
            vendor = (
                attrs['auto_buy_vendor'] if 'auto_buy_vendor' in attrs
                else getattr(self.instance, 'auto_buy_vendor', '')
            ) or ''
            vendor = vendor.strip()
            region = attrs.get('region') or getattr(self.instance, 'region', '') or ''
            if vendor:
                allowed = Store.AUTO_BUY_VENDORS_BY_REGION.get(region, ())
                if vendor not in allowed:
                    labels = dict(Store.AUTO_BUY_VENDOR_CHOICES)
                    names = ', '.join(labels[v] for v in allowed) or 'none'
                    raise ValidationError({
                        'auto_buy_vendor': (
                            f'{labels.get(vendor, vendor)} is not available for region {region or "?"}. '
                            f'Choose one of: {names}.'
                        ),
                    })
            if 'auto_buy_vendor' in attrs:
                attrs['auto_buy_vendor'] = vendor
        if 'auto_buy_vendors' in attrs:
            self._validate_auto_buy_vendors(attrs)
        else:
            self._auto_buy_rows = None
            self._validate_auto_buy_account(attrs)
        return attrs

    def to_representation(self, instance):
        from stores.auto_buy import entries_payload

        data = super().to_representation(instance)
        data['auto_buy_vendors'] = entries_payload(instance)
        return data

    def _validate_auto_buy_vendors(self, attrs):
        """Every row: a vendor offered for the Region (once), and the owner's account for it or a new one."""
        rows = attrs.pop('auto_buy_vendors') or []
        region = attrs.get('region') or getattr(self.instance, 'region', '') or ''
        allowed = Store.AUTO_BUY_VENDORS_BY_REGION.get(region, ())
        labels = dict(Store.AUTO_BUY_VENDOR_CHOICES)
        owner = self._account_owner()
        clean, seen = [], set()
        for row in rows:
            vendor = str(row.get('vendor') or '').strip()
            if not vendor:
                continue
            label = labels.get(vendor, vendor)
            if vendor not in allowed:
                raise ValidationError({'auto_buy_vendors': f'{label} is not available for region {region or "?"}.'})
            if vendor in seen:
                raise ValidationError({'auto_buy_vendors': f'{label} is listed twice.'})
            seen.add(vendor)
            account, new = None, None
            new_raw = row.get('account_new') or None
            name = ' '.join(str((new_raw or {}).get('name') or '').split())
            if name and region == 'USA':
                # A US buying laptop makes the Chrome profile itself, from the account's name.
                if len(name) > 100:
                    raise ValidationError({'auto_buy_vendors': f'{label}: the account name is too long.'})
                if owner is not None and PurchaseAccount.objects.filter(user=owner, name__iexact=name).exists():
                    raise ValidationError({'auto_buy_vendors': f'You already have a purchase account named {name}. '
                                                               'Choose it in the list, or type another name.'})
                new = {'name': name, 'chrome_profile': name, 'email': str(new_raw.get('email') or '').strip()}
            elif new_raw:
                profile = str(new_raw.get('chrome_profile') or '').strip()
                if not profile:
                    raise ValidationError({'auto_buy_vendors': f'{label}: Chrome profile is required for a new purchase account.'})
                new = {'chrome_profile': profile, 'email': str(new_raw.get('email') or '').strip()}
            elif row.get('account'):
                account = PurchaseAccount.objects.filter(pk=row['account']).first()
                if account is None or owner is None or account.user_id != owner.id:
                    raise ValidationError({'auto_buy_vendors': f'{label}: choose one of your own purchase accounts.'})
                if account.vendor != vendor or account.region != region:
                    raise ValidationError({'auto_buy_vendors': f'{label}: that purchase account is for a different vendor or region.'})
            clean.append({
                'vendor': vendor, 'account': account, 'new': new, 'region': region,
                'schedule': self._auto_process_schedule(row, label, region),
            })
        self._auto_buy_rows = clean
        self._new_auto_buy_account = None
        self._auto_buy_legacy_touched = False
        attrs['auto_buy_vendor'] = clean[0]['vendor'] if clean else ''
        attrs['auto_buy_account'] = clean[0]['account'] if clean else None

    @staticmethod
    def _auto_process_schedule(row, label, region):
        """Scheduled ordering for one vendor row, or None when the request does not send it."""
        from stores.auto_buy import default_timezone
        from sync.run_schedules import KIND_UPDATE, normalize_run_times, normalize_timezone

        if not any(k in row for k in ('auto_process', 'process_times', 'process_timezone')):
            return None
        on = str(row.get('auto_process')).strip().lower() in ('1', 'true', 'yes', 'on')
        raw_times = row.get('process_times') or []
        try:
            times = normalize_run_times(raw_times, KIND_UPDATE) if (on or raw_times) else []
            tz = normalize_timezone(row.get('process_timezone') or default_timezone(region))
        except ValueError as exc:
            raise ValidationError({'auto_buy_vendors': f'{label} order schedule: {exc}'}) from None
        return {'auto_process': on, 'process_times': times, 'process_timezone': tz}

    def _account_owner(self):
        req = self.context.get('request')
        return getattr(self.instance, 'user', None) or getattr(req, 'user', None)

    def _validate_auto_buy_account(self, attrs):
        """The purchase account Process buys with: the owner's, same vendor and region as the store.

        ``auto_buy_account_new`` ({chrome_profile, email}) creates or reuses the owner's account for that
        vendor instead of picking an existing one. Clearing the vendor clears the account.
        """
        touched = any(k in attrs for k in ('auto_buy_vendor', 'region', 'auto_buy_account', 'auto_buy_account_new'))
        self._auto_buy_legacy_touched = touched
        if not touched:
            return
        vendor = attrs['auto_buy_vendor'] if 'auto_buy_vendor' in attrs else getattr(self.instance, 'auto_buy_vendor', '')
        region = attrs.get('region') or getattr(self.instance, 'region', '') or ''
        new = attrs.pop('auto_buy_account_new', None) or None
        self._new_auto_buy_account = None
        if not vendor:
            attrs['auto_buy_account'] = None
            return
        if new:
            profile = str(new.get('chrome_profile') or '').strip()
            if not profile:
                raise ValidationError({'auto_buy_account_new': 'Chrome profile is required for the purchase account.'})
            self._new_auto_buy_account = {
                'vendor': vendor, 'region': region, 'chrome_profile': profile,
                'email': str(new.get('email') or '').strip(),
            }
            attrs['auto_buy_account'] = None
            return
        acct = attrs['auto_buy_account'] if 'auto_buy_account' in attrs else getattr(self.instance, 'auto_buy_account', None)
        if acct is None:
            return
        owner = self._account_owner()
        if owner is None or acct.user_id != owner.id:
            raise ValidationError({'auto_buy_account': 'Choose one of your own purchase accounts.'})
        if acct.vendor != vendor or acct.region != region:
            if 'auto_buy_account' in attrs:
                raise ValidationError({'auto_buy_account': 'That purchase account is for a different vendor or region.'})
            attrs['auto_buy_account'] = None  # vendor changed: the old account no longer fits

    def _get_or_create_account(self, store, vendor, region, profile, email, name=None):
        """``name``: always a new account. Otherwise the one with this Chrome profile, when there is one."""
        found = PurchaseAccount.objects.filter(user=store.user, vendor=vendor, region=region, chrome_profile=profile)
        if region == 'USA' and email:  # another sign-in name is another account, whatever its Chrome profile
            found = found.filter(email__in=('', email))
        acct = None if name else found.first()
        if acct is None:
            label = name or dict(Store.AUTO_BUY_VENDOR_CHOICES).get(vendor, vendor)
            name, n = label, 2
            while PurchaseAccount.objects.filter(user=store.user, name=name).exists():
                name, n = f'{label} {n}', n + 1
            acct = PurchaseAccount.objects.create(
                user=store.user, name=name, vendor=vendor, region=region, chrome_profile=profile, email=email,
            )
        elif email and acct.email != email:
            acct.email = email
            acct.save(update_fields=['email'])
        return acct

    def _apply_auto_buy(self, store):
        """After save: create new accounts and write the store's vendor rows."""
        from stores.auto_buy import set_auto_buy_entries

        rows = getattr(self, '_auto_buy_rows', None)
        if rows is not None:
            entries = []
            for r in rows:
                account = r['account']
                if r['new'] and store.user_id:
                    account = self._get_or_create_account(
                        store, r['vendor'], r['region'], r['new']['chrome_profile'], r['new']['email'],
                        name=r['new'].get('name'),
                    )
                entries.append((r['vendor'], account))
            schedules = {r['vendor']: r['schedule'] for r in rows if r.get('schedule') is not None}
            set_auto_buy_entries(store, entries, schedules)
            return
        touched = getattr(self, '_auto_buy_legacy_touched', False)
        self._apply_new_auto_buy_account(store)
        if touched:
            store.refresh_from_db(fields=['auto_buy_vendor', 'auto_buy_account'])
            set_auto_buy_entries(store, [(store.auto_buy_vendor, store.auto_buy_account)] if store.auto_buy_vendor else [])

    def _apply_new_auto_buy_account(self, store):
        """Create (or reuse) the owner's purchase account given in the Auto Purchasing step and link it."""
        spec = getattr(self, '_new_auto_buy_account', None)
        if not spec or not store.user_id:
            return
        acct = self._get_or_create_account(store, spec['vendor'], spec['region'], spec['chrome_profile'], spec['email'])
        store.auto_buy_account = acct
        store.save(update_fields=['auto_buy_account'])

    def get_auto_buy_account_detail(self, obj):
        a = obj.auto_buy_account
        if a is None:
            return None
        return {'id': str(a.id), 'name': a.name, 'vendor': a.vendor, 'chrome_profile': a.chrome_profile, 'email': a.email}

    def get_shopify_connected(self, obj):
        return bool(
            getattr(obj, 'shopify_enabled', False)
            and (getattr(obj, 'shopify_shop_domain', None) or '').strip()
            and (getattr(obj, 'shopify_client_id', None) or '').strip()
            and (getattr(obj, 'shopify_client_secret', None) or '').strip()
        )

    def get_shopify_has_credentials(self, obj):
        return bool(
            (getattr(obj, 'shopify_client_id', None) or '').strip()
            and (getattr(obj, 'shopify_client_secret', None) or '').strip()
        )

    def get_temu_connected(self, obj):
        return bool(
            (getattr(obj, 'temu_app_key', None) or '').strip()
            and (getattr(obj, 'temu_app_secret', None) or '').strip()
            and (getattr(obj, 'temu_access_token', None) or '').strip()
        )

    def _apply_shopify_fields(self, validated_data, *, instance=None, marketplace=None, management_mode=''):
        from listings.shopify.client import normalize_location_id, normalize_shop_domain
        from listings.shopify.orders import SHOPIFY_ORDER_MARKETPLACES
        from stores.credentials import marketplace_kind

        req = self.context['request'].data
        if marketplace_kind(marketplace) == 'shopify':
            self._apply_shopify_store_fields(validated_data, instance=instance)
            return
        touched = any(
            key in req
            for key in (
                'shopify_enabled',
                'shopify_shop_domain',
                'shopify_client_id',
                'shopify_client_secret',
                'shopify_location_id',
            )
        )
        if not touched and instance is None:
            validated_data['shopify_enabled'] = False
            return
        if not touched:
            return

        enabled_raw = req.get('shopify_enabled', validated_data.get('shopify_enabled'))
        if enabled_raw is None and instance is not None:
            enabled = bool(instance.shopify_enabled)
        elif isinstance(enabled_raw, str):
            enabled = enabled_raw.strip().lower() in ('1', 'true', 'yes', 'on')
        else:
            enabled = bool(enabled_raw)

        kind = marketplace_kind(marketplace)
        if enabled:
            if (management_mode or '') != 'full_store':
                raise ValidationError({
                    'shopify_enabled': 'Shopify order sync is only available for managed stores.',
                })
            if kind not in SHOPIFY_ORDER_MARKETPLACES:
                raise ValidationError({
                    'shopify_enabled': (
                        'Shopify order sync is only available for Reverb, Lasoo, MyDeal, Etsy, '
                        'Bunnings, and Temu.'
                    ),
                })

        if 'shopify_shop_domain' in req:
            domain = normalize_shop_domain(req.get('shopify_shop_domain') or '')
            validated_data['shopify_shop_domain'] = domain
        else:
            domain = normalize_shop_domain(
                validated_data.get('shopify_shop_domain')
                or (instance.shopify_shop_domain if instance else '')
                or ''
            )

        if 'shopify_location_id' in req:
            validated_data['shopify_location_id'] = normalize_location_id(req.get('shopify_location_id') or '')

        incoming_id = (req.get('shopify_client_id') or '').strip()
        incoming_secret = (req.get('shopify_client_secret') or '').strip()
        if incoming_id:
            validated_data['shopify_client_id'] = incoming_id
        elif instance is None:
            validated_data.pop('shopify_client_id', None)
        else:
            validated_data.pop('shopify_client_id', None)
        if incoming_secret:
            validated_data['shopify_client_secret'] = incoming_secret
        else:
            validated_data.pop('shopify_client_secret', None)

        existing_id = incoming_id or ((instance.shopify_client_id or '').strip() if instance else '')
        existing_secret = incoming_secret or ((instance.shopify_client_secret or '').strip() if instance else '')
        if enabled:
            if not domain.endswith('.myshopify.com'):
                raise ValidationError({
                    'shopify_shop_domain': 'Enter the shop .myshopify.com domain (not the public website).',
                })
            if not existing_id:
                raise ValidationError({
                    'shopify_client_id': 'Shopify Client ID is required when Connect Shopify is on.',
                })
            if not existing_secret:
                raise ValidationError({
                    'shopify_client_secret': 'Shopify Client secret is required when Connect Shopify is on.',
                })
        validated_data['shopify_enabled'] = enabled
        if incoming_id or incoming_secret:
            validated_data['shopify_access_token'] = ''
            validated_data['shopify_token_expires_at'] = None

    def _apply_shopify_store_fields(self, validated_data, *, instance=None):
        """A Shopify store: the Shopify fields are the store's own connection.

        Shop domain, Client ID and Client secret are required (blank secret on edit
        keeps the saved one). The order copy (``shopify_enabled``) stays off: orders
        are not copied into the same shop they would come from.
        """
        from listings.shopify.client import normalize_location_id, normalize_shop_domain

        req = self.context['request'].data
        validated_data['shopify_enabled'] = False
        if 'shopify_shop_domain' in req or instance is None:
            domain = normalize_shop_domain(req.get('shopify_shop_domain') or '')
            validated_data['shopify_shop_domain'] = domain
        else:
            domain = normalize_shop_domain(instance.shopify_shop_domain or '')
        if not domain.endswith('.myshopify.com'):
            raise ValidationError({
                'shopify_shop_domain': 'Enter the shop .myshopify.com domain (not the public website).',
            })
        if 'shopify_location_id' in req:
            validated_data['shopify_location_id'] = normalize_location_id(req.get('shopify_location_id') or '')

        incoming_id = (req.get('shopify_client_id') or '').strip()
        incoming_secret = (req.get('shopify_client_secret') or '').strip()
        validated_data.pop('shopify_client_id', None)
        validated_data.pop('shopify_client_secret', None)
        if incoming_id:
            validated_data['shopify_client_id'] = incoming_id
        if incoming_secret:
            validated_data['shopify_client_secret'] = incoming_secret
        if not (incoming_id or ((instance.shopify_client_id or '').strip() if instance else '')):
            raise ValidationError({'shopify_client_id': 'Shopify Client ID is required.'})
        if not (incoming_secret or ((instance.shopify_client_secret or '').strip() if instance else '')):
            raise ValidationError({'shopify_client_secret': 'Shopify Client secret is required.'})
        domain_changed = instance is not None and domain != normalize_shop_domain(instance.shopify_shop_domain or '')
        if incoming_id or incoming_secret or domain_changed:
            validated_data['shopify_access_token'] = ''
            validated_data['shopify_token_expires_at'] = None

    def _latest_runs(self, obj):
        """Newest ScheduledRun per (kind, vendor) for this store, cached per serializer."""
        from sync.run_schedules import latest_runs_by_key

        cache = self.__dict__.setdefault('_latest_runs_cache', {})
        key = str(obj.pk)
        if key not in cache:
            cache[key] = latest_runs_by_key(obj)
        return cache[key]

    def get_sync_schedule(self, obj):
        from sync.run_schedules import KIND_UPDATE, run_info, sync_schedule_run_times

        try:
            sched = obj.sync_schedule
        except Exception:
            return None
        return {
            'id': str(sched.id),
            'enabled': sched.is_active,
            'schedule_type': sched.schedule_type,
            'crontab_hour': sched.crontab_hour,
            'crontab_minute': sched.crontab_minute,
            'crontab_day_of_week': sched.crontab_day_of_week,
            'interval_seconds': sched.interval_seconds,
            'timezone': sched.timezone,
            'run_times': sync_schedule_run_times(sched),
            'retry_failed_cycles': sched.retry_failed_cycles,
            'last_run': sched.last_run.isoformat() if sched.last_run else None,
            **run_info(self._latest_runs(obj).get((KIND_UPDATE, None))),
        }

    def get_auto_scrape(self, obj):
        from sync.run_schedules import KIND_SCRAPE, run_info

        try:
            sched = obj.auto_scrape_schedule
        except Exception:
            return None
        latest = self._latest_runs(obj).get((KIND_SCRAPE, None))
        if latest is not None:
            info = run_info(latest)
        else:
            # Runs from before Auto Scheduling kept their result on the schedule row.
            info = {
                'last_run_at': sched.last_run_at.isoformat() if sched.last_run_at else None,
                'last_finished_at': sched.last_finished_at.isoformat() if sched.last_finished_at else None,
                'last_status': sched.last_status or '',
                'last_summary': sched.last_summary or {},
            }
        return {
            'enabled': sched.is_active,
            'run_times': list(sched.run_times or []),
            'timezone': sched.timezone,
            'retry_failed_cycles': sched.retry_failed_cycles,
            'push_after': False,  # Auto Scraping never pushes
            **info,
        }

    def get_vendor_schedules(self, obj):
        """Own run times per vendor: ``{'scrape': [...], 'update': [...]}``."""
        from sync.models import VendorSchedule
        from sync.run_schedules import KIND_SCRAPE, KIND_UPDATE, run_info

        out = {KIND_SCRAPE: [], KIND_UPDATE: []}
        rows = VendorSchedule.objects.filter(store=obj).select_related('vendor').order_by('vendor__name')
        latest = None
        for row in rows:
            if latest is None:
                latest = self._latest_runs(obj)
            out.setdefault(row.kind, []).append({
                'vendor_id': str(row.vendor_id),
                'vendor_name': row.vendor.name if row.vendor else '',
                'enabled': row.is_active,
                'run_times': list(row.run_times or []),
                'timezone': row.timezone,
                'retry_failed_cycles': row.retry_failed_cycles,
                **run_info(latest.get((row.kind, str(row.vendor_id)))),
            })
        return out

    def create(self, validated_data):
        from vendor.models import Vendor
        from marketplace.models import Marketplace
        from sync.models import SyncSchedule
        user = self.context['request'].user
        req = self.context['request'].data
        marketplace_id = req.get('marketplace_id') or req.get('marketplace')
        mkt = None
        if marketplace_id:
            try:
                mkt = Marketplace.objects.get(id=marketplace_id)
                validated_data['marketplace'] = mkt
            except Marketplace.DoesNotExist:
                pass
        from stores.credentials import (
            requires_structured_credentials,
            validate_api_token_shape,
            verify_store_connection,
            works_without_api,
        )

        is_kogan = bool(mkt and (str(mkt.code or '').strip().lower() == 'kogan' or str(mkt.name or '').strip().lower() == 'kogan'))
        is_mydeal = bool(mkt and (str(mkt.code or '').strip().lower() == 'mydeal' or str(mkt.name or '').strip().lower() == 'mydeal'))
        is_lasoo = bool(mkt and (str(mkt.code or '').strip().lower() == 'lasoo' or str(mkt.name or '').strip().lower() == 'lasoo'))
        is_bunnings = bool(mkt and (str(mkt.code or '').strip().lower() == 'bunnings' or str(mkt.name or '').strip().lower() == 'bunnings'))
        is_temu = bool(mkt and (str(mkt.code or '').strip().lower() == 'temu' or str(mkt.name or '').strip().lower() == 'temu'))
        is_shopify = bool(mkt and (str(mkt.code or '').strip().lower() == 'shopify' or str(mkt.name or '').strip().lower() == 'shopify'))
        is_structured = bool(mkt and requires_structured_credentials(mkt))
        management_mode = (req.get('management_mode') or validated_data.get('management_mode') or 'inventory_only').strip()
        if management_mode not in ('inventory_only', 'full_store'):
            raise ValidationError({'management_mode': 'Management mode must be inventory_only or full_store.'})
        validated_data['management_mode'] = management_mode
        if management_mode == 'full_store':
            from stores.credentials import marketplace_kind
            kind = marketplace_kind(mkt)
            if kind not in ('reverb', 'lasoo', 'mydeal', 'etsy', 'bunnings', 'temu', 'shopify'):
                raise ValidationError({
                    'marketplace': (
                        'Managed stores are only available for Reverb, Lasoo, MyDeal, Etsy, '
                        'Bunnings, Temu, and Shopify right now.'
                    ),
                })
            if kind == 'mydeal':
                method = (req.get('mydeal_setup_method') or validated_data.get('mydeal_setup_method') or 'upload').strip()
                if method != 'api':
                    raise ValidationError({
                        'mydeal_setup_method': 'MyDeal managed store requires API connection (not upload templates).',
                    })
        self._apply_shopify_fields(
            validated_data,
            marketplace=mkt,
            management_mode=management_mode,
        )
        if is_lasoo:
            # Lasoo uses per-environment AuthKeys, not Store.api_token.
            staging_key = (req.get('lasoo_staging_auth_key') or '').strip()
            if not staging_key:
                raise ValidationError({'lasoo_staging_auth_key': 'Lasoo staging AuthKey is required.'})
            validated_data.setdefault('api_token', '')
        if is_bunnings:
            from listings.bunnings.client import DEFAULT_PRODUCTION_BASE_URL

            env = (req.get('bunnings_environment') or validated_data.get('bunnings_environment') or 'production').strip()
            if env not in ('staging', 'production'):
                env = 'production'
            validated_data['bunnings_environment'] = env
            if env == 'production':
                base_url = (
                    (req.get('bunnings_production_base_url') or validated_data.get('bunnings_production_base_url') or '')
                    .strip()
                    or DEFAULT_PRODUCTION_BASE_URL
                )
                shop_key = (req.get('bunnings_production_shop_key') or validated_data.get('bunnings_production_shop_key') or '').strip()
                if not shop_key:
                    raise ValidationError({'bunnings_production_shop_key': 'Bunnings production SHOP_KEY is required.'})
                validated_data['bunnings_production_base_url'] = base_url
                validated_data['bunnings_production_shop_key'] = shop_key
            else:
                base_url = (req.get('bunnings_staging_base_url') or validated_data.get('bunnings_staging_base_url') or '').strip()
                shop_key = (req.get('bunnings_staging_shop_key') or validated_data.get('bunnings_staging_shop_key') or '').strip()
                if not base_url:
                    raise ValidationError({'bunnings_staging_base_url': 'Bunnings staging base URL is required.'})
                if not shop_key:
                    raise ValidationError({'bunnings_staging_shop_key': 'Bunnings staging SHOP_KEY is required.'})
                validated_data['bunnings_staging_base_url'] = base_url
                validated_data['bunnings_staging_shop_key'] = shop_key
            validated_data.setdefault('api_token', '')
        if is_temu:
            from listings.temu.client import normalize_region

            region = normalize_region(
                req.get('region') or validated_data.get('region') or req.get('temu_region') or 'AU'
            )
            validated_data['temu_region'] = region
            validated_data['temu_base_url'] = (
                req.get('temu_base_url') or validated_data.get('temu_base_url') or ''
            ).strip()
            app_key = (req.get('temu_app_key') or validated_data.get('temu_app_key') or '').strip()
            app_secret = (req.get('temu_app_secret') or validated_data.get('temu_app_secret') or '').strip()
            if not app_key:
                raise ValidationError({'temu_app_key': 'Temu App Key is required.'})
            if not app_secret:
                raise ValidationError({'temu_app_secret': 'Temu App Secret is required.'})
            validated_data['temu_app_key'] = app_key
            validated_data['temu_app_secret'] = app_secret

            access_token = (
                req.get('temu_access_token') or validated_data.get('temu_access_token') or ''
            ).strip()
            auth_code = (req.get('temu_auth_code') or '').strip()
            mall_id = (req.get('temu_mall_id') or validated_data.get('temu_mall_id') or '').strip()
            if not access_token and auth_code:
                from stores.credentials import exchange_temu_code

                ok, msg, tokens = exchange_temu_code(
                    app_key,
                    app_secret,
                    auth_code,
                    region=region,
                    base_url=validated_data['temu_base_url'],
                )
                if not ok:
                    raise ValidationError({'temu_auth_code': msg})
                access_token = tokens.get('access_token') or ''
                mall_id = mall_id or (tokens.get('mall_id') or '')
            if not access_token:
                raise ValidationError({
                    'temu_access_token': (
                        'Temu Access Token is required. Paste the token from Seller Center, '
                        'or use Connect Temu to authorize the app.'
                    ),
                })
            validated_data['temu_access_token'] = access_token
            validated_data['temu_mall_id'] = mall_id
            validated_data.setdefault('api_token', '')
        if is_mydeal:
            method = (req.get('mydeal_setup_method') or 'upload').strip()
            if method not in ('upload', 'api'):
                raise ValidationError({'mydeal_setup_method': 'Mydeal setup must be upload or api.'})
            validated_data['mydeal_setup_method'] = method
            if method == 'api':
                env = (req.get('mydeal_environment') or validated_data.get('mydeal_environment') or 'sandbox').strip()
                if env not in ('sandbox', 'production'):
                    env = 'sandbox'
                validated_data['mydeal_environment'] = env
                prefix = 'mydeal_sandbox' if env == 'sandbox' else 'mydeal_production'
                required = {
                    f'{prefix}_base_url': 'base URL',
                    f'{prefix}_client_id': 'ClientID',
                    f'{prefix}_client_secret': 'ClientSecret',
                    f'{prefix}_seller_id': 'SellerID',
                    f'{prefix}_seller_token': 'SellerToken',
                }
                for field, label in required.items():
                    val = (req.get(field) or validated_data.get(field) or '').strip()
                    if not val:
                        raise ValidationError({field: f'MyDeal {env} {label} is required for API connection.'})
                    validated_data[field] = val
            validated_data.setdefault('api_token', '')
        if is_kogan:
            # Kogan uses Google Sheets service account JSON + spreadsheet details, not Store.api_token.
            if not (req.get('kogan_sheet_id') or '').strip():
                raise ValidationError({'kogan_sheet_id': 'Spreadsheet ID is required for Kogan.'})
            if not (req.get('kogan_tab_name') or '').strip():
                raise ValidationError({'kogan_tab_name': 'Tab name is required for Kogan.'})
            # Accept either explicit kogan JSON field or legacy api_token containing JSON.
            has_json = bool((req.get('kogan_service_account_json') or '').strip() or (validated_data.get('kogan_service_account_json') or '').strip())
            if not has_json and not (req.get('api_token') or '').strip():
                raise ValidationError({'kogan_service_account_json': 'Upload service account JSON for Kogan (or paste it into API token).'})
        elif is_mydeal or is_lasoo or is_bunnings or is_temu:
            pass
        elif is_shopify:
            # Shopify uses the shop domain + Client ID/secret fields, not Store.api_token.
            validated_data['api_token'] = ''
        else:
            token_raw = (req.get('api_token') or '').strip()
            if works_without_api(mkt, management_mode, token_raw):
                validated_data['api_token'] = ''
                is_structured = False  # nothing to check with Etsy
            elif not token_raw:
                raise ValidationError({'api_token': 'API key is required.'})
            if is_structured:
                validated_data['api_token'] = validate_api_token_shape(mkt, token_raw)
        sched_raw = req.get('sync_schedule')
        if not sched_raw or not isinstance(sched_raw, dict) or not sched_raw.get('enabled', False):
            raise ValidationError({'sync_schedule': 'Scheduled updates are required. Choose the run times.'})
        # Check the Auto Scheduling settings before anything is saved.
        self._validate_schedule_payloads(req, management_mode)

        price_settings_data = req.get('vendor_price_settings', [])
        inventory_settings_data = req.get('vendor_inventory_settings', [])
        store_data = {
            k: v
            for k, v in validated_data.items()
            if k in (
                'name',
                'region',
                'auto_buy_vendor',
                'auto_buy_account',
                'management_mode',
                'api_token',
                'marketplace',
                'is_active',
                # Kogan
                'kogan_service_account_json',
                'kogan_sheet_id',
                'kogan_tab_name',
                'kogan_sku_column',
                'kogan_stock_column',
                'kogan_price_column',
                'kogan_rrp_column',
                'kogan_first_price_column',
                'mydeal_setup_method',
                'mydeal_environment',
                'mydeal_sandbox_base_url',
                'mydeal_production_base_url',
                'mydeal_sandbox_client_id',
                'mydeal_sandbox_client_secret',
                'mydeal_sandbox_seller_id',
                'mydeal_sandbox_seller_token',
                'mydeal_production_client_id',
                'mydeal_production_client_secret',
                'mydeal_production_seller_id',
                'mydeal_production_seller_token',
                # Lasoo (managed stores)
                'lasoo_environment',
                'lasoo_staging_base_url',
                'lasoo_production_base_url',
                'lasoo_staging_auth_key',
                'lasoo_production_auth_key',
                # Bunnings (managed stores)
                'bunnings_environment',
                'bunnings_staging_base_url',
                'bunnings_production_base_url',
                'bunnings_staging_shop_key',
                'bunnings_production_shop_key',
                # Temu (managed stores)
                'temu_region',
                'temu_base_url',
                'temu_app_key',
                'temu_app_secret',
                'temu_access_token',
                'temu_mall_id',
                'shopify_enabled',
                'shopify_shop_domain',
                'shopify_client_id',
                'shopify_client_secret',
                'shopify_location_id',
                'shopify_access_token',
                'shopify_token_expires_at',
            )
        }
        if store_data.get('name'):
            store_data['name'] = store_data['name'].strip()
        if mkt and Store.objects.filter(
            user=user, name=store_data.get('name', ''), marketplace=mkt, orphaned_at__isnull=True,
        ).exists():
            raise ValidationError({
                'name': f'A store named "{store_data.get("name")}" already exists for this marketplace.',
            })

        from stores.orphan import (
            find_orphaned_store,
            fingerprint_from_create_payload,
            reclaim_store,
            re_orphan_store,
        )

        fingerprint = fingerprint_from_create_payload(marketplace=mkt, store_data=store_data)
        orphan = find_orphaned_store(marketplace=mkt, fingerprint=fingerprint)
        if orphan is not None:
            store = reclaim_store(orphan, user, store_data=store_data)
            self._validate_inventory_covers_price_vendors(price_settings_data, inventory_settings_data)
            self._save_vendor_price_settings(store, price_settings_data, Vendor)
            self._save_vendor_inventory_settings(store, inventory_settings_data, Vendor)
            self._save_sync_schedule(store, req.get('sync_schedule'), SyncSchedule)
            self._save_auto_scrape(store, req.get('auto_scrape'))
            if is_structured or (is_mydeal and store.mydeal_setup_method == 'api') or is_lasoo or is_bunnings or is_temu or is_shopify:
                ok, err_msg = verify_store_connection(store)
                if not ok:
                    re_orphan_store(store)
                    if is_shopify:
                        field = 'shopify_client_secret'
                    elif is_mydeal:
                        field = 'mydeal_setup_method'
                    elif is_bunnings:
                        field = 'bunnings_production_shop_key' if (store.bunnings_environment or 'production') == 'production' else 'bunnings_staging_shop_key'
                    elif is_lasoo:
                        field = 'lasoo_staging_auth_key'
                    elif is_temu:
                        field = 'temu_access_token'
                    else:
                        field = 'api_token'
                    raise ValidationError({
                        field: err_msg or 'Marketplace rejected these credentials.',
                    })
            return store

        try:
            store = Store.objects.create(user=user, **store_data)
        except IntegrityError as exc:
            if 'uq_store_user_name_marketplace' in str(exc) or 'UNIQUE constraint failed' in str(exc):
                raise ValidationError({
                    'name': 'A store with this name and marketplace already exists.',
                }) from None
            raise
        self._validate_inventory_covers_price_vendors(price_settings_data, inventory_settings_data)
        self._save_vendor_price_settings(store, price_settings_data, Vendor)
        self._save_vendor_inventory_settings(store, inventory_settings_data, Vendor)
        self._save_sync_schedule(store, req.get('sync_schedule'), SyncSchedule)
        self._save_auto_scrape(store, req.get('auto_scrape'))

        if is_structured or (is_mydeal and store.mydeal_setup_method == 'api') or is_lasoo or is_bunnings or is_temu or is_shopify:
            ok, err_msg = verify_store_connection(store)
            if not ok:
                store.delete()
                if is_shopify:
                    field = 'shopify_client_secret'
                elif is_mydeal:
                    field = 'mydeal_setup_method'
                elif is_bunnings:
                    field = 'bunnings_production_shop_key' if (store.bunnings_environment or 'production') == 'production' else 'bunnings_staging_shop_key'
                elif is_lasoo:
                    field = 'lasoo_staging_auth_key'
                elif is_temu:
                    field = 'temu_access_token'
                else:
                    field = 'api_token'
                raise ValidationError({
                    field: err_msg or 'Marketplace rejected these credentials.',
                })

        self._apply_auto_buy(store)
        return store

    def update(self, instance, validated_data):
        from vendor.models import Vendor
        from marketplace.models import Marketplace
        from sync.models import SyncSchedule
        req = self.context['request'].data
        # Check the Auto Scheduling settings before anything is saved.
        self._validate_schedule_payloads(req, instance.management_mode)
        MYDEAL_SECRET_FIELDS = (
            'mydeal_sandbox_client_id',
            'mydeal_sandbox_client_secret',
            'mydeal_sandbox_seller_id',
            'mydeal_sandbox_seller_token',
            'mydeal_production_client_id',
            'mydeal_production_client_secret',
            'mydeal_production_seller_id',
            'mydeal_production_seller_token',
        )
        BUNNINGS_SECRET_FIELDS = (
            'bunnings_staging_shop_key',
            'bunnings_production_shop_key',
        )
        TEMU_SECRET_FIELDS = (
            'temu_app_key',
            'temu_app_secret',
            'temu_access_token',
        )
        self._apply_shopify_fields(
            validated_data,
            instance=instance,
            marketplace=instance.marketplace,
            management_mode=req.get('management_mode') or instance.management_mode,
        )
        for attr, value in validated_data.items():
            if attr in (
                'name',
                'region',
                'auto_buy_vendor',
                'auto_buy_account',
                'management_mode',
                'api_token',
                'marketplace',
                'is_active',
                # Kogan
                'kogan_service_account_json',
                'kogan_sheet_id',
                'kogan_tab_name',
                'kogan_sku_column',
                'kogan_stock_column',
                'kogan_price_column',
                'kogan_rrp_column',
                'kogan_first_price_column',
                'mydeal_setup_method',
                'mydeal_environment',
                'mydeal_sandbox_base_url',
                'mydeal_production_base_url',
                *MYDEAL_SECRET_FIELDS,
                # Lasoo (managed stores)
                'lasoo_environment',
                'lasoo_staging_base_url',
                'lasoo_production_base_url',
                'lasoo_staging_auth_key',
                'lasoo_production_auth_key',
                # Bunnings (managed stores)
                'bunnings_environment',
                'bunnings_staging_base_url',
                'bunnings_production_base_url',
                'bunnings_staging_shop_key',
                'bunnings_production_shop_key',
                # Temu (managed stores)
                'temu_region',
                'temu_base_url',
                'temu_mall_id',
                *TEMU_SECRET_FIELDS,
                'shopify_enabled',
                'shopify_shop_domain',
                'shopify_client_id',
                'shopify_client_secret',
                'shopify_location_id',
                'shopify_access_token',
                'shopify_token_expires_at',
            ):
                if attr in (
                    'lasoo_staging_auth_key',
                    'lasoo_production_auth_key',
                    'shopify_client_id',
                    'shopify_client_secret',
                    *MYDEAL_SECRET_FIELDS,
                    *BUNNINGS_SECRET_FIELDS,
                    *TEMU_SECRET_FIELDS,
                ) and not (value or '').strip() and attr != 'shopify_access_token':
                    # Blank secret in a PATCH means "keep the existing value".
                    continue
                setattr(instance, attr, value)
        marketplace_id = req.get('marketplace_id') or req.get('marketplace')
        if marketplace_id is not None:
            try:
                mkt = Marketplace.objects.get(id=marketplace_id) if marketplace_id else None
                instance.marketplace = mkt
            except Marketplace.DoesNotExist:
                pass
        from stores.credentials import requires_structured_credentials, validate_api_token_shape, verify_store_connection

        mkt_now = instance.marketplace
        is_kogan = bool(mkt_now and (str(mkt_now.code or '').strip().lower() == 'kogan' or str(mkt_now.name or '').strip().lower() == 'kogan'))
        is_mydeal = bool(mkt_now and (str(mkt_now.code or '').strip().lower() == 'mydeal' or str(mkt_now.name or '').strip().lower() == 'mydeal'))
        is_bunnings = bool(mkt_now and (str(mkt_now.code or '').strip().lower() == 'bunnings' or str(mkt_now.name or '').strip().lower() == 'bunnings'))
        is_temu = bool(mkt_now and (str(mkt_now.code or '').strip().lower() == 'temu' or str(mkt_now.name or '').strip().lower() == 'temu'))
        is_shopify = bool(mkt_now and (str(mkt_now.code or '').strip().lower() == 'shopify' or str(mkt_now.name or '').strip().lower() == 'shopify'))
        is_structured = bool(mkt_now and requires_structured_credentials(mkt_now))
        token_in_request = 'api_token' in validated_data or bool((req.get('api_token') or '').strip())
        if is_mydeal and 'mydeal_setup_method' in req:
            method = (req.get('mydeal_setup_method') or '').strip()
            if method and method not in ('upload', 'api'):
                raise ValidationError({'mydeal_setup_method': 'Mydeal setup must be upload or api.'})
            if method == 'api':
                env = (req.get('mydeal_environment') or instance.mydeal_environment or 'sandbox').strip()
                if env not in ('sandbox', 'production'):
                    env = 'sandbox'
                instance.mydeal_environment = env
                prefix = 'mydeal_sandbox' if env == 'sandbox' else 'mydeal_production'
                base_url = (req.get(f'{prefix}_base_url') or getattr(instance, f'{prefix}_base_url', '') or '').strip()
                if not base_url:
                    raise ValidationError({f'{prefix}_base_url': f'MyDeal {env} base URL is required for API connection.'})
                for suffix, label in (
                    ('client_id', 'ClientID'),
                    ('client_secret', 'ClientSecret'),
                    ('seller_id', 'SellerID'),
                    ('seller_token', 'SellerToken'),
                ):
                    field = f'{prefix}_{suffix}'
                    incoming = (req.get(field) or '').strip()
                    existing = (getattr(instance, field, None) or '').strip()
                    if not incoming and not existing:
                        raise ValidationError({field: f'MyDeal {env} {label} is required for API connection.'})
            if method:
                instance.mydeal_setup_method = method
            if method == 'api' and (instance.management_mode or '') == 'full_store':
                pass  # allowed
            if method == 'upload' and (req.get('management_mode') or instance.management_mode) == 'full_store':
                raise ValidationError({
                    'mydeal_setup_method': 'MyDeal managed store requires API connection (not upload templates).',
                })
        if is_kogan:
            if 'kogan_sheet_id' in req and not (req.get('kogan_sheet_id') or '').strip():
                raise ValidationError({'kogan_sheet_id': 'Spreadsheet ID is required for Kogan.'})
            if 'kogan_tab_name' in req and not (req.get('kogan_tab_name') or '').strip():
                raise ValidationError({'kogan_tab_name': 'Tab name is required for Kogan.'})
        verify_new_credentials = False
        if is_shopify and any(
            k in req
            for k in ('shopify_shop_domain', 'shopify_client_id', 'shopify_client_secret', 'shopify_location_id')
        ):
            verify_new_credentials = True
        if is_bunnings and any(k in req for k in ('bunnings_environment', 'bunnings_staging_base_url', 'bunnings_production_base_url', *BUNNINGS_SECRET_FIELDS)):
            verify_new_credentials = True
        if is_temu:
            from listings.temu.client import normalize_region

            instance.temu_region = normalize_region(instance.region or instance.temu_region)
        if is_temu and any(k in req for k in ('temu_base_url', 'temu_auth_code', 'region', *TEMU_SECRET_FIELDS)):
            auth_code = (req.get('temu_auth_code') or '').strip()
            if auth_code:
                from stores.credentials import exchange_temu_code

                app_key = (req.get('temu_app_key') or instance.temu_app_key or '').strip()
                app_secret = (req.get('temu_app_secret') or instance.temu_app_secret or '').strip()
                if not app_key or not app_secret:
                    raise ValidationError({
                        'temu_auth_code': 'Temu App Key and App Secret are required before authorizing.',
                    })
                ok, msg, tokens = exchange_temu_code(
                    app_key,
                    app_secret,
                    auth_code,
                    region=instance.region or instance.temu_region,
                    base_url=(req.get('temu_base_url') or instance.temu_base_url or ''),
                )
                if not ok:
                    raise ValidationError({'temu_auth_code': msg})
                instance.temu_access_token = tokens.get('access_token') or instance.temu_access_token
                if tokens.get('mall_id'):
                    instance.temu_mall_id = tokens['mall_id']
            verify_new_credentials = True
        if is_structured and token_in_request:
            token_raw = (validated_data.get('api_token') or req.get('api_token') or '').strip()
            if token_raw:
                verify_new_credentials = True
                normalized = validate_api_token_shape(mkt_now, token_raw)
                instance.api_token = normalized
                validated_data['api_token'] = normalized
        if instance.name:
            instance.name = instance.name.strip()
        if Store.objects.filter(
            user=instance.user, name=instance.name, marketplace=instance.marketplace,
        ).exclude(pk=instance.pk).exists():
            raise ValidationError({
                'name': f'A store named "{instance.name}" already exists for this marketplace.',
            })

        def _persist_store_changes():
            try:
                instance.save()
            except IntegrityError as exc:
                if 'uq_store_user_name_marketplace' in str(exc) or 'UNIQUE constraint failed' in str(exc):
                    raise ValidationError({
                        'name': 'A store with this name and marketplace already exists.',
                    }) from None
                raise
            price_in = 'vendor_price_settings' in req
            inv_in = 'vendor_inventory_settings' in req
            if price_in and inv_in:
                self._validate_inventory_covers_price_vendors(
                    req['vendor_price_settings'], req['vendor_inventory_settings'],
                )
            elif inv_in and not price_in:
                price_snapshot = [
                    {'vendor_id': str(x.vendor_id)}
                    for x in instance.vendor_price_settings.all()
                ]
                self._validate_inventory_covers_price_vendors(price_snapshot, req['vendor_inventory_settings'])
            elif price_in and not inv_in:
                inv_snapshot = [
                    {'vendor_id': str(x.vendor_id)}
                    for x in instance.vendor_inventory_settings.all()
                ]
                self._validate_inventory_covers_price_vendors(req['vendor_price_settings'], inv_snapshot)

            if price_in:
                self._save_vendor_price_settings(instance, req['vendor_price_settings'], Vendor)
            if inv_in:
                self._save_vendor_inventory_settings(instance, req['vendor_inventory_settings'], Vendor)
            if 'sync_schedule' in req:
                self._save_sync_schedule(instance, req['sync_schedule'], SyncSchedule)
            if 'auto_scrape' in req:
                self._save_auto_scrape(instance, req['auto_scrape'])

        if verify_new_credentials:
            from django.db import transaction

            with transaction.atomic():
                _persist_store_changes()
                ok, err_msg = verify_store_connection(instance)
                if not ok:
                    if is_bunnings:
                        env = instance.bunnings_environment or 'production'
                        field = 'bunnings_production_shop_key' if env == 'production' else 'bunnings_staging_shop_key'
                    elif is_temu:
                        field = 'temu_access_token'
                    elif is_shopify:
                        field = 'shopify_client_secret'
                    else:
                        field = 'api_token'
                    raise ValidationError({
                        field: err_msg or 'Marketplace rejected these credentials.',
                    })
        else:
            _persist_store_changes()

        self._apply_auto_buy(instance)
        return instance

    @staticmethod
    def _clamp_non_negative(val, default=0, as_type=Decimal):
        try:
            v = as_type(str(val))
        except Exception:
            return as_type(str(default))
        return max(v, as_type(str(0)))

    _PRICE_TIER_MAX = Decimal('999999999')
    _PRICE_TIER_EPS = Decimal('0.000001')

    def _validate_price_settings_payload(self, data):
        """Match frontend priceRangeValidation: continuous tiers, last To = 999999999."""
        if not isinstance(data, list):
            return
        _c = self._clamp_non_negative
        max_v = self._PRICE_TIER_MAX
        eps = self._PRICE_TIER_EPS

        for item in data:
            vendor_id = item.get('vendor_id') or item.get('vendor')
            if not vendor_id:
                continue
            ranges = item.get('range_margins') or []
            if not ranges:
                raise ValidationError({'vendor_price_settings': 'Each vendor needs at least one price tier.'})

            from_vals = []
            to_vals = []

            for ri, r in enumerate(ranges):
                from_v = _c(r.get('from_value', 0) or 0)
                to_raw = r.get('to_value')
                try:
                    if to_raw in (None, '', 'MAX') or str(to_raw).strip().upper() == 'MAX':
                        to_dec = None
                    else:
                        to_dec = Decimal(str(to_raw))
                        to_dec = max(to_dec, Decimal('0'))
                except Exception:
                    to_dec = None

                margin = _c(r.get('margin_percentage', 0) or 0)

                if from_v < 0:
                    raise ValidationError({'vendor_price_settings': f'Price tier {ri + 1}: "From" must be non-negative.'})
                if to_dec is not None and to_dec < 0:
                    raise ValidationError({'vendor_price_settings': f'Price tier {ri + 1}: "To" must be non-negative.'})
                if to_dec is not None and from_v > to_dec:
                    raise ValidationError({'vendor_price_settings': f'Price tier {ri + 1}: "From" cannot be greater than "To".'})
                if margin < 0:
                    raise ValidationError({'vendor_price_settings': f'Price tier {ri + 1}: Margin must be zero or greater.'})

                from_vals.append(from_v)
                to_vals.append(to_dec)

            for i in range(len(ranges) - 1):
                if to_vals[i] is None:
                    raise ValidationError({
                        'vendor_price_settings': (
                            f'Price tiers must be continuous: tier {i + 1} needs a maximum before starting tier {i + 2}.'
                        ),
                    })

            for i in range(1, len(ranges)):
                prev_to = to_vals[i - 1]
                curr_from = from_vals[i]
                if prev_to is not None and curr_from is not None and abs(curr_from - prev_to) > eps:
                    raise ValidationError({
                        'vendor_price_settings': (
                            f'Price ranges must be continuous: after a tier ending at {prev_to}, '
                            f'the next tier must start at {prev_to} (not {curr_from}).'
                        ),
                    })

            last_to = to_vals[-1]
            if last_to is None or abs(last_to - max_v) > eps:
                raise ValidationError({
                    'vendor_price_settings': f'The last price tier "To" must be {max_v}.',
                })

    @staticmethod
    def _validate_inventory_covers_price_vendors(price_data, inventory_data):
        """Every vendor with price settings must have inventory settings (same request or DB)."""
        if not isinstance(price_data, list):
            price_data = []
        if not isinstance(inventory_data, list):
            inventory_data = []
        price_vendors = set()
        for item in price_data:
            vid = item.get('vendor_id') or item.get('vendor')
            if vid:
                price_vendors.add(str(vid))
        inv_vendors = set()
        for item in inventory_data:
            vid = item.get('vendor_id') or item.get('vendor')
            if vid:
                inv_vendors.add(str(vid))
        missing = price_vendors - inv_vendors
        if not missing:
            return
        raise ValidationError({
            'vendor_inventory_settings': (
                'Each vendor configured under Price must also have Inventory ranges. '
                f'Missing vendor id(s): {", ".join(sorted(missing))}.'
            ),
        })

    def _save_vendor_price_settings(self, store, data, Vendor):
        if not isinstance(data, list):
            return
        self._validate_price_settings_payload(data)
        _c = self._clamp_non_negative
        StoreVendorPriceSettings.objects.filter(store=store).delete()
        for item in data:
            vendor_id = item.get('vendor_id') or item.get('vendor')
            if not vendor_id:
                continue
            try:
                vendor = Vendor.objects.get(id=vendor_id)
            except Vendor.DoesNotExist:
                continue
            rrp_margin = item.get('mydeal_rrp_margin_percentage')
            rrp_margin_dec = None
            if rrp_margin not in (None, ''):
                rrp_margin_dec = _c(rrp_margin, default=0)
            kogan_price_margin = item.get('kogan_price_margin_percentage')
            kogan_price_margin_dec = None
            if kogan_price_margin not in (None, ''):
                kogan_price_margin_dec = _c(kogan_price_margin, default=0)
            ps = StoreVendorPriceSettings.objects.create(
                store=store, vendor=vendor,
                purchase_tax_percentage=_c(item.get('purchase_tax_percentage', 0) or 0),
                marketplace_fees_percentage=_c(item.get('marketplace_fees_percentage', 0) or 0),
                mydeal_rrp_margin_percentage=rrp_margin_dec,
                kogan_price_margin_percentage=kogan_price_margin_dec,
                multiplier=max(0.0, float(item.get('multiplier', 1) or 1)),
                optional_fee=max(0.0, float(item.get('optional_fee', 0) or 0)),
                rounding_option=str(item.get('rounding_option', 'none') or 'none'),
                continuous_update=bool(item.get('continuous_update')),
            )
            for rm in item.get('range_margins', []):
                to_val = rm.get('to_value')
                try:
                    to_value = Decimal(str(to_val)) if to_val not in (None, '', 'MAX') and str(to_val).upper() != 'MAX' else None
                except Exception:
                    to_value = None
                from_val = _c(rm.get('from_value', 0) or 0)
                if to_value is not None:
                    to_value = max(to_value, Decimal('0'))
                pr = StorePriceRange.objects.create(
                    from_value=from_val,
                    to_value=to_value,
                )
                margin_type = str(rm.get('margin_type', 'percentage') or 'percentage')
                if margin_type not in ('percentage', 'fixed', 'direct'):
                    margin_type = 'percentage'
                margin_val = _c(rm.get('margin_percentage', 0) or 0)
                StorePriceRangeMargin.objects.create(
                    price_settings=ps, price_range=pr,
                    margin_type=margin_type,
                    margin_percentage=margin_val,
                    minimum_margin_cents=0,
                    dont_pay_discount_percentage=None,
                )

    def _save_vendor_inventory_settings(self, store, data, Vendor):
        if not isinstance(data, list):
            return
        _c = self._clamp_non_negative
        valid_items = [i for i in data if (i.get('vendor_id') or i.get('vendor')) and (i.get('range_multipliers') or [])]
        if data and not valid_items:
            raise ValidationError({'vendor_inventory_settings': 'Add at least one vendor with inventory ranges (multiplier or fixed value).'})
        # Preserve Nora Excel files across delete/recreate of inventory settings.
        existing_nora = {}
        for old in StoreVendorInventorySettings.objects.filter(store=store).select_related('vendor'):
            if old.nora_inventory_file or old.inventory_file_bytes:
                existing_nora[str(old.vendor_id)] = {
                    'file': old.nora_inventory_file.name if old.nora_inventory_file else '',
                    'uploaded_at': old.nora_inventory_uploaded_at,
                    'original_name': old.nora_inventory_original_name or '',
                    'file_bytes': bytes(old.inventory_file_bytes) if old.inventory_file_bytes else b'',
                }
        StoreVendorInventorySettings.objects.filter(store=store).delete()
        for item in data:
            vendor_id = item.get('vendor_id') or item.get('vendor')
            if not vendor_id:
                continue
            try:
                vendor = Vendor.objects.get(id=vendor_id)
            except Vendor.DoesNotExist:
                continue
            inv = StoreVendorInventorySettings.objects.create(
                store=store, vendor=vendor,
                rule_type=str(item.get('rule_type', 'multiplier') or 'multiplier'),
                default_multiplier=_c(item.get('default_multiplier', 1) or 1),
                default_value=max(0, int(item.get('default_value', 1) or 1)),
                zero_if_low=item.get('zero_if_low', True) if item.get('zero_if_low') is not False else False,
            )
            preserved = existing_nora.get(str(vendor.id))
            if preserved and (preserved.get('file') or preserved.get('file_bytes')):
                if preserved.get('file'):
                    inv.nora_inventory_file.name = preserved['file']
                inv.inventory_file_bytes = preserved.get('file_bytes') or None
                inv.nora_inventory_uploaded_at = preserved.get('uploaded_at')
                inv.nora_inventory_original_name = preserved.get('original_name') or ''
                inv.save(update_fields=[
                    'nora_inventory_file',
                    'inventory_file_bytes',
                    'nora_inventory_uploaded_at',
                    'nora_inventory_original_name',
                ])
            for rm in item.get('range_multipliers', []):
                to_val = rm.get('to_value')
                try:
                    to_value = Decimal(str(to_val)) if to_val not in (None, '', 'MAX') and str(to_val).upper() != 'MAX' else None
                except Exception:
                    to_value = None
                from_val = _c(rm.get('from_value', 0) or 0)
                if to_value is not None:
                    to_value = max(to_value, Decimal('0'))
                range_type = str(rm.get('range_type', 'multiplier') or 'multiplier')
                fixed_val = rm.get('fixed_value')
                if fixed_val is not None and fixed_val != '':
                    try:
                        fixed_val = max(0, int(fixed_val))
                    except (ValueError, TypeError):
                        fixed_val = None
                else:
                    fixed_val = None
                StoreInventoryRangeMultiplier.objects.create(
                    inventory_settings=inv,
                    from_value=from_val,
                    to_value=to_value,
                    range_type=range_type,
                    multiplier=_c(rm.get('multiplier', 1) or 1),
                    fixed_value=fixed_val,
                )

    @staticmethod
    def _clean_schedule_card(data, kind, field, management_mode):
        """Validate one card payload (``sync_schedule`` / ``auto_scrape``). None when off or absent."""
        from vendor.models import Vendor
        from sync.run_schedules import normalize_card_payload

        if data is None:
            return None
        if not isinstance(data, dict):
            raise ValidationError({field: 'Must be an object.'})
        if not data.get('enabled', False):
            return None
        try:
            clean = normalize_card_payload(data, kind)
        except ValueError as exc:
            raise ValidationError({field: str(exc)}) from None
        vendors = clean.get('vendors') or []
        if vendors:
            ids = [row['vendor_id'] for row in vendors]
            try:
                found = set(str(v) for v in Vendor.objects.filter(pk__in=ids).values_list('id', flat=True))
            except Exception:  # noqa: BLE001 — a malformed id
                found = set()
            if any(i not in found for i in ids):
                raise ValidationError({field: 'Vendor times: one of the vendors was not found.'})
        return clean

    def _validate_schedule_payloads(self, req, management_mode):
        from sync.run_schedules import KIND_SCRAPE, KIND_UPDATE

        if 'sync_schedule' in req:
            self._clean_schedule_card(req.get('sync_schedule'), KIND_UPDATE, 'sync_schedule', management_mode)
        if 'auto_scrape' in req:
            self._clean_schedule_card(req.get('auto_scrape'), KIND_SCRAPE, 'auto_scrape', management_mode)

    @staticmethod
    def _save_vendor_schedules(store, kind, rows, tz_name):
        """Replace the store's vendor times of ``kind`` with ``rows``.

        A new row, or one whose times or timezone change, only fires from the next
        run time on, so saving a few minutes after a run time does not start a run.
        """
        from django.utils import timezone as dj_tz

        from sync.models import VendorSchedule

        now = dj_tz.now()
        existing = {str(r.vendor_id): r for r in VendorSchedule.objects.filter(store=store, kind=kind)}
        keep = set()
        for row in rows:
            vid = row['vendor_id']
            keep.add(vid)
            obj = existing.get(vid)
            if obj is None:
                VendorSchedule.objects.create(
                    store=store, vendor_id=vid, kind=kind, is_active=True,
                    run_times=row['run_times'], timezone=tz_name,
                    retry_failed_cycles=row['retry_failed_cycles'], last_triggered_at=now,
                )
                continue
            changed = obj.run_times != row['run_times'] or obj.timezone != tz_name or not obj.is_active
            obj.run_times = row['run_times']
            obj.timezone = tz_name
            obj.retry_failed_cycles = row['retry_failed_cycles']
            obj.is_active = True
            fields = ['run_times', 'timezone', 'retry_failed_cycles', 'is_active', 'updated_at']
            if changed:
                obj.last_triggered_at = now
                fields.append('last_triggered_at')
            obj.save(update_fields=fields)
        stale = [vid for vid in existing if vid not in keep]
        if stale:
            VendorSchedule.objects.filter(store=store, kind=kind, vendor_id__in=stale).delete()

    def _save_sync_schedule(self, store, data, SyncSchedule):
        """Save Scheduled Updates. Off deletes the schedule (vendor times are kept)."""
        from django.utils import timezone as dj_tz

        from sync.run_schedules import KIND_UPDATE

        if not data or not isinstance(data, dict):
            return
        if not data.get('enabled', False):
            SyncSchedule.objects.filter(store=store).delete()
            return
        clean = self._clean_schedule_card(data, KIND_UPDATE, 'sync_schedule', store.management_mode)
        times = clean['run_times']
        first_h, first_m = (int(x) for x in times[0].split(':'))
        defaults = {
            # Crontab fields mirror the first run time for older readers; run_times is used.
            'schedule_type': 'crontab',
            'crontab_hour': str(first_h),
            'crontab_minute': str(first_m),
            'crontab_day_of_week': '*',
            'crontab_day_of_month': '*',
            'crontab_month_of_year': '*',
            'interval_seconds': None,
            'timezone': clean['timezone'],
            'run_times': times,
            'retry_failed_cycles': clean['retry_failed_cycles'],
            'is_active': True,
        }
        current = SyncSchedule.objects.filter(store=store).first()
        if (
            current is None
            or not current.is_active
            or list(current.run_times or []) != times
            or current.timezone != clean['timezone']
        ):
            defaults['last_triggered_at'] = dj_tz.now()
        SyncSchedule.objects.update_or_create(store=store, defaults=defaults)
        if clean.get('vendors') is not None:
            self._save_vendor_schedules(store, KIND_UPDATE, clean['vendors'], clean['timezone'])

    def _save_auto_scrape(self, store, data):
        """Save Auto Scraping settings. Off keeps the row (and its vendor times) but deactivates it."""
        from django.utils import timezone as dj_tz

        from sync.models import AutoScrapeSchedule
        from sync.run_schedules import KIND_SCRAPE

        if data is None:
            return
        if not isinstance(data, dict):
            raise ValidationError({'auto_scrape': 'Must be an object.'})
        if not data.get('enabled', False):
            AutoScrapeSchedule.objects.filter(store=store).update(is_active=False)
            return
        clean = self._clean_schedule_card(data, KIND_SCRAPE, 'auto_scrape', store.management_mode)
        defaults = {
            'run_times': clean['run_times'],
            'timezone': clean['timezone'],
            'retry_failed_cycles': clean['retry_failed_cycles'],
            'push_after': False,  # Auto Scraping never pushes to the marketplace.
            'is_active': True,
        }
        current = AutoScrapeSchedule.objects.filter(store=store).first()
        if (
            current is None
            or not current.is_active
            or list(current.run_times or []) != clean['run_times']
            or current.timezone != clean['timezone']
        ):
            defaults['last_triggered_at'] = dj_tz.now()
        AutoScrapeSchedule.objects.update_or_create(store=store, defaults=defaults)
        if clean.get('vendors') is not None:
            self._save_vendor_schedules(store, KIND_SCRAPE, clean['vendors'], clean['timezone'])
