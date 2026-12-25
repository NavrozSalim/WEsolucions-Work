"""DRF permission helpers for product module access."""

from rest_framework.permissions import BasePermission

from users.permissions_defs import PERMISSION_KEYS


class HasProductPermission(BasePermission):
    """
    Require a product permission key on the view:
      permission_classes = [IsAuthenticated, HasProductPermission]
      required_product_permission = 'catalog'
    Super Users and standalone accounts always pass.
    """

    message = 'You do not have permission to access this module.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        key = getattr(view, 'required_product_permission', None)
        if not key:
            return True
        return user.has_product_permission(key)


class HasOrdersPermission(BasePermission):
    """Orders module: Super Users, standalone accounts and platform staff, or members given Orders access."""

    message = 'You do not have permission to access Orders.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if getattr(user, 'is_staff', False) or getattr(user, 'is_superuser', False):
            return True
        return user.has_product_permission('orders')


class _NeedsPermission(BasePermission):
    keys = ()
    message = 'You do not have permission to access this module.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if getattr(user, 'is_staff', False) or getattr(user, 'is_superuser', False):
            return True
        permissions = user.effective_permissions()
        return any(permissions.get(key) for key in self.keys)


def needs_permission(*keys):
    """
    Permission class for a view: the user has at least one of these product permissions.
      permission_classes = [IsAuthenticated, needs_permission('catalog')]
    Name every page that calls the endpoint, so no page breaks: the Orders page also reads the Bunnings carriers.
    Super Users, standalone accounts and platform staff always pass.
    """
    unknown = set(keys) - set(PERMISSION_KEYS)
    if not keys or unknown:
        raise ValueError(f'Unknown product permission: {sorted(unknown)}')
    return type('NeedsPermission', (_NeedsPermission,), {'keys': keys})
