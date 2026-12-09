"""Refresh view that answers 401, not 500, when the token's user has been deleted."""
from django.contrib.auth import get_user_model
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.views import TokenRefreshView


def password_fingerprint(user):
    """Short keyed digest of the password hash; changes whenever the password does."""
    import hashlib
    import hmac
    from django.conf import settings
    return hmac.new(settings.SECRET_KEY.encode(), (user.password or '').encode(),
                    hashlib.sha256).hexdigest()[:16]


def install_password_claim():
    """Stamp every refresh token with the password fingerprint at issue time."""
    from rest_framework_simplejwt.tokens import RefreshToken
    original = RefreshToken.for_user.__func__

    def for_user(cls, user):
        token = original(cls, user)
        token['pwd'] = password_fingerprint(user)
        return token

    RefreshToken.for_user = classmethod(for_user)


class SafeTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        try:
            from rest_framework_simplejwt.tokens import RefreshToken
            token = RefreshToken(attrs['refresh'])
            user = get_user_model().objects.get(pk=token['user_id'])
            claim = token.payload.get('pwd')
            if claim is not None and claim != password_fingerprint(user):
                raise AuthenticationFailed('Password changed; sign in again.', code='password_changed')
            return super().validate(attrs)
        except get_user_model().DoesNotExist:
            raise AuthenticationFailed('No active account found for this token.', code='no_active_account')


class SafeTokenRefreshView(TokenRefreshView):
    serializer_class = SafeTokenRefreshSerializer
