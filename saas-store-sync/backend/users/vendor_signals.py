from django.db.models.signals import pre_delete
from django.dispatch import receiver

from users.models import Organization, User


@receiver(pre_delete, sender=Organization)
def delete_organization_vendor_logins(sender, instance, **kwargs):
    # Ordinary legacy users can survive an organization deletion. Vendor logins cannot.
    User.objects.filter(organization=instance, account_type='vendor').delete()
