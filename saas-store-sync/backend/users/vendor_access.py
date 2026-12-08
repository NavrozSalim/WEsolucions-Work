"""Deny vendor accounts all server routes except their explicit portal allowlist."""
from django.http import JsonResponse
from django.utils.deprecation import MiddlewareMixin
from rest_framework.exceptions import APIException
from rest_framework_simplejwt.authentication import JWTAuthentication


class VendorAccessMiddleware(MiddlewareMixin):
    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if request.META.get('HTTP_AUTHORIZATION', '').startswith('Bearer '):
            try:
                result = JWTAuthentication().authenticate(request)
            except APIException:
                return None  # DRF handles invalid/expired credentials.
            if result:
                user = result[0]
        if getattr(user, 'account_type', '') != 'vendor':
            return None
        allowed = {
            'user_profile': {'GET'},
            'vendor_inventory': {'GET', 'POST'},
            'vendor_inventory_export': {'GET'},
            'vendor_orders': {'GET'},
            'vendor_order_detail': {'PATCH'},
            'token_refresh': {'POST'},
        }
        name = request.resolver_match.url_name
        if request.method not in allowed.get(name, set()):
            return JsonResponse({'detail': 'Vendor accounts can only access Inventory and Orders.'}, status=403)
