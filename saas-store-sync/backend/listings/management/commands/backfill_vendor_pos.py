"""Give a Vendor PO to every existing order tied to a file vendor (run once after deploy).

The vendor Orders page does this itself on first use, but that first request then has to
read every order of the organization. Running this command ahead of time avoids the wait.
"""
from django.core.management.base import BaseCommand

from listings.vendor_orders import scan_vendor_pos
from users.models import Organization, User
from users.org_scope import stores_for_user


class Command(BaseCommand):
    help = 'Assign Vendor POs to existing orders for organizations with a vendor login.'

    def add_arguments(self, parser):
        parser.add_argument('--all', action='store_true', help='Include organizations without a vendor login.')

    def handle(self, *args, **options):
        orgs = Organization.objects.all()
        if not options['all']:
            orgs = orgs.filter(pk__in=User.objects.filter(account_type='vendor').values('organization_id'))
        for org in orgs.select_related('owner'):
            if org.owner is None:
                continue
            seen = scan_vendor_pos(org.pk, stores_for_user(org.owner), full=True)
            self.stdout.write(f'{org.name}: checked {seen} order(s).')
