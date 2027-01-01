"""Remove all orders of the US stores, for a fresh start. Shows the numbers first and asks; AU stores are never touched."""
from itertools import groupby

from django.core.management.base import BaseCommand, CommandError

from listings.order_retention import retention_days
from listings.remove_orders import RemoveOrdersError, bought_keys, remove_orders, us_stores


class Command(BaseCommand):
    help = 'Remove all orders of the US stores. Shows them first; nothing is removed until you type REMOVE.'

    def handle(self, *args, **options):
        found = False
        for email, group in groupby(us_stores(), key=lambda s: s.user.email):
            found, stores, total = True, list(group), 0
            self.stdout.write(f'\nUS stores of {email}:')
            for store in stores:
                n, bought = store.marketplace_orders.count(), len(bought_keys(store))
                total += n
                kind = store.marketplace.name if store.marketplace else '-'
                self.stdout.write(f'  {store.name} ({kind}): {n} orders, {bought} of them bought')
            self.stdout.write(
                f'All {total} orders of these {len(stores)} stores are removed, with their checks, vendor order numbers and '
                f'tracking numbers. They can be linked back for {retention_days()} days, then they are deleted for good.\n'
                'The app keeps only the numbers of the bought ones, to warn you when one comes in again.')
            try:
                answer = input('Type REMOVE and press Enter to remove them, or only Enter to keep them: ')
            except EOFError:
                answer = ''
            if answer.strip() != 'REMOVE':
                self.stdout.write('Nothing was removed.')
                continue
            try:
                done = remove_orders(stores)
            except RemoveOrdersError as exc:
                raise CommandError(str(exc)) from None
            self.stdout.write(f'Removed {sum(n for n, _ in done.values())} orders. '
                              f'{sum(k for _, k in done.values())} bought order numbers are kept.')
        if not found:
            self.stdout.write('The US stores have no orders.')
