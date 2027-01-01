"""Remove all orders of the US stores, for a fresh start. Shows the numbers first and asks; AU stores are never touched."""
from collections import Counter
from itertools import groupby

from django.core.management.base import BaseCommand, CommandError

from listings.order_retention import retention_days
from listings.remove_orders import (
    RemoveOrdersError, bought_keys, not_open_orders, remove_not_open, remove_orders, us_stores,
)


class Command(BaseCommand):
    help = 'Remove all orders of the US stores. Shows them first; nothing is removed until you type REMOVE.'

    def add_arguments(self, parser):
        parser.add_argument('--not-open', action='store_true', help=(
            'Only the Reverb and Etsy orders that do not wait for shipment (shipped, cancelled, refunded, not paid) and that '
            'were not bought, tracked or shipped with this app.'))

    def handle(self, *args, **options):
        remove = self.not_open if options['not_open'] else self.all_orders
        groups = [(email, list(stores)) for email, stores in groupby(us_stores(), key=lambda s: s.user.email)]
        if not any([remove(email, stores) for email, stores in groups]):
            self.stdout.write('The US stores have no such orders.' if options['not_open'] else 'The US stores have no orders.')

    def sure(self) -> bool:
        try:
            answer = input('Type REMOVE and press Enter to remove them, or only Enter to keep them: ')
        except EOFError:
            answer = ''
        if answer.strip() != 'REMOVE':
            self.stdout.write('Nothing was removed.')
            return False
        return True

    def not_open(self, email, stores) -> bool:
        found = {store: ids for store in stores if (ids := not_open_orders(store))}
        if not found:
            return False
        self.stdout.write(f'\nUS stores of {email}, orders that do not wait for shipment:')
        for store, ids in found.items():
            what = ', '.join(f'{n} {word}' for word, n in sorted(Counter(ids.values()).items(), key=lambda x: (-x[1], x[0])))
            self.stdout.write(f'  {store.name} ({store.marketplace.name}): {len(ids)} of {store.marketplace_orders.count()} '
                              f'orders ({what})')
        self.stdout.write(f'Orders that wait for shipment stay, and orders that were bought, tracked or shipped with this app. '
                          f'The others can be linked back for {retention_days()} days, then they are deleted for good.')
        if self.sure():
            self.stdout.write(f'Removed {remove_not_open(found)} orders.')
        return True

    def all_orders(self, email, stores) -> bool:
        total = 0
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
        if self.sure():
            try:
                done = remove_orders(stores)
            except RemoveOrdersError as exc:
                raise CommandError(str(exc)) from None
            self.stdout.write(f'Removed {sum(n for n, _ in done.values())} orders. '
                              f'{sum(k for _, k in done.values())} bought order numbers are kept.')
        return True
