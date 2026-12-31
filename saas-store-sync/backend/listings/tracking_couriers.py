"""Couriers for Upload tracking: which courier to pick on Kogan / Big W / Reverb / Etsy for the carrier the vendor shows.

The carrier text the Tracking Bot reads ("Delivery By Amazon", "Shipped with Australia Post") is turned into one
carrier name (``carrier_name``). ``MAPPED`` is the courier mapping file (Tracking Name -> marketplace courier);
a courier the user saved in the Couriers window replaces it. A Big W courier "Other: <name>" means: pick Other
and type <name> in the Others box. A carrier the marketplace has no courier for (``NOT_ON``) is not uploaded.
"""
from __future__ import annotations

import re

# Carrier text on the vendor's tracking page -> one carrier name, matched as whole words. First match wins.
CARRIER_ALIASES = (
    ('Australia Post', ('australia post', 'auspost', 'aus post', 'australiapost', 'australia parcel post')),
    ('StarTrack', ('startrack', 'star track')),
    ('CouriersPlease', ('couriers please', 'couriersplease', 'courier please')),
    ('Fastway', ('fastway',)),
    ('Aramex', ('aramex',)),
    ('DHL', ('dhl',)),
    ('Team Global Express', ('team global express', 'team gobal express', 'tge', 'toll')),
    ('TNT', ('tnt',)),
    ('FedEx', ('fedex', 'fed ex')),
    ('Sendle', ('sendle',)),
    ('Allied Express', ('allied express', 'allied')),
    ('Hunter Express', ('hunter express', 'hunterexpress')),
    ('Direct Freight Express', ('direct freight', 'directfreight')),
    ('Parcel Freight Logistics', ('parcel freight logistics', 'parcel freight', 'pf logistics', 'pflogistics')),
    ('Yun Express', ('yun express', 'yunexpress')),
    ('UPS', ('ups',)),
    ('ECMS Express', ('ecms express', 'ecms')),
    ('Dragonfly', ('dragonfly',)),
    ('DPD', ('dpd',)),
    ('CODExpress', ('codexpress', 'cod express')),
    ('4PX', ('4px',)),
    ('USPS', ('usps', 'us postal service', 'u.s. postal service', 'united states postal service')),
    ('Amazon', ('amazon',)),
)
_ALIAS_RES = tuple((name, tuple(re.compile(r'(?<![a-z0-9])' + re.escape(w) + r'(?![a-z0-9])') for w in words))
                   for name, words in CARRIER_ALIASES)
CARRIERS = [name for name, _ in CARRIER_ALIASES if name not in ('Amazon', 'USPS')]
# Reverb and Etsy (US stores). Any other carrier is known by the name that was typed for it.
US_MARKETPLACES = ('reverb', 'etsy')
US_CARRIERS = ['USPS', 'UPS', 'FedEx', 'DHL']

# The courier mapping file: carrier -> what to pick in the marketplace's courier list. Used unless the user saved
# another courier for the carrier.
MAPPED = {
    'bigw': {'Yun Express': 'YunExpress', 'UPS': 'UPS', 'Team Global Express': 'Team Global Express',
             'Parcel Freight Logistics': 'Other: Parcel Freight Logistics', 'Hunter Express': 'Hunter Express',
             'FedEx': 'FedEx', 'Fastway': 'Aramex', 'ECMS Express': 'Other: ECMS Express',
             'Dragonfly': 'Dragonfly Australia', 'DPD': 'Other: DPD',
             'Direct Freight Express': 'Direct Freight Express', 'CouriersPlease': 'Couriers Please',
             'CODExpress': 'Other: CODExpress', 'Australia Post': 'Australia Post', 'Aramex': 'Aramex',
             'Allied Express': 'Allied Express', '4PX': '4PX'},
    'kogan': {'Yun Express': 'Yun Express', 'UPS': 'UPS', 'Team Global Express': 'Team Global Express',
              'Parcel Freight Logistics': 'Parcel Freight Logistics', 'Hunter Express': 'Hunter Express',
              'FedEx': 'FedEX', 'Fastway': 'Fastway', 'Dragonfly': 'Dragonfly',
              'Direct Freight Express': 'Direct Freight Express', 'CouriersPlease': 'Couriers Please',
              'CODExpress': 'CODExpress', 'Australia Post': 'Australia Post', 'Aramex': 'Aramex',
              'Allied Express': 'Allied Express', '4PX': '4PX'},
    'reverb': {name: name for name in US_CARRIERS},
    'etsy': {name: name for name in US_CARRIERS},
}
# Carriers the marketplace has no courier for ("Not Found" in the mapping file): not uploaded.
NOT_ON = {'kogan': {'ECMS Express', 'DPD'}, 'bigw': set()}
# Carriers not in the mapping file: a suggestion only, used once the user saves it.
SUGGESTED = {
    'kogan': {'StarTrack': 'StarTrack', 'DHL': 'DHL', 'TNT': 'TNT', 'Sendle': 'Sendle'},
    'bigw': {'StarTrack': 'StarTrack', 'DHL': 'DHL', 'TNT': 'TNT', 'Sendle': 'Sendle'},
}
# Australia Post article numbers: 23 letters / digits (36QT4180587301000931505, 3697B306387401002010905).
AUSPOST_NUMBER_RE = re.compile(r'^[0-9][0-9A-Z]{22}$')


def clean_number(number) -> str:
    return re.sub(r'\s+', '', str(number or '')).upper()


def is_tba(number) -> bool:
    """Amazon's own delivery numbers (TBA...): only Amazon can track them, so they are never uploaded."""
    return clean_number(number).startswith('TBA')


def carrier_name(raw, number='') -> str:
    """One carrier name for the vendor's carrier text ('' when unknown). A number Amazon labels "Amazon" (or
    shows no carrier for) that is not a TBA one is named by its format (Australia Post)."""
    text = ' '.join(str(raw or '').split()).lower()
    name = ''
    for canon, patterns in _ALIAS_RES:
        if text and any(p.search(text) for p in patterns):
            name = canon
            break
    if name in ('', 'Amazon') and number and not is_tba(number):
        if AUSPOST_NUMBER_RE.match(clean_number(number)):
            return 'Australia Post'
    return name


def carrier_on(marketplace, raw, number='') -> str:
    """``carrier_name`` for an upload to this marketplace. US: a carrier without a known name keeps the typed one."""
    name = carrier_name(raw, number)
    return name or (' '.join(str(raw or '').split())[:100] if marketplace in US_MARKETPLACES else '')


def saved_couriers(user, marketplace) -> dict:
    """{carrier name: courier} the user saved for this marketplace."""
    from .models import TrackingCourier

    if user is None:
        return {}
    return {c.carrier: c.courier for c in TrackingCourier.objects.filter(user=user, marketplace=marketplace)}


def upload_couriers(user, marketplace) -> dict:
    """{carrier name: courier} used for uploads: the mapping file, with the user's saved couriers on top."""
    return {**MAPPED.get(marketplace, {}), **saved_couriers(user, marketplace)}


def no_courier_reason(name, marketplace, label='') -> str:
    """Why a carrier is not uploaded when it has no courier."""
    if not name:
        return ''
    if name in NOT_ON.get(marketplace, ()):
        return f"{label or marketplace} has no courier for {name}: upload it by hand"
    return f"no courier saved for {name}"


def courier_table(user, marketplace, seen=()) -> list[dict]:
    """Rows for the Couriers window: every known carrier plus any seen on orders, with the saved courier, the
    mapping file's courier (``default``, used when nothing is saved) and a suggestion for unmapped carriers."""
    saved = saved_couriers(user, marketplace)
    known = US_CARRIERS if marketplace in US_MARKETPLACES else CARRIERS
    names = list(dict.fromkeys([*known, *[s for s in seen if s and s != 'Amazon'], *saved]))
    mapped = MAPPED.get(marketplace, {})
    sugg = SUGGESTED.get(marketplace, {})
    not_on = NOT_ON.get(marketplace, set())
    return [{'carrier': n, 'courier': saved.get(n, ''), 'default': mapped.get(n, ''),
             'not_on_marketplace': n in not_on, 'suggestion': sugg.get(n, '')} for n in names]


def save_couriers(user, marketplace, rows) -> int:
    """Save the Couriers window: a blank courier (or the mapping file's own courier) removes the saved one, so the
    mapping file is used. Returns how many are saved now."""
    from .models import TrackingCourier

    mapped = MAPPED.get(marketplace, {})
    for row in rows or []:
        carrier = ' '.join(str((row or {}).get('carrier') or '').split())[:100]
        courier = ' '.join(str((row or {}).get('courier') or '').split())[:255]
        if not carrier:
            continue
        if courier and courier != mapped.get(carrier):
            TrackingCourier.objects.update_or_create(user=user, marketplace=marketplace, carrier=carrier,
                                                     defaults={'courier': courier})
        else:
            TrackingCourier.objects.filter(user=user, marketplace=marketplace, carrier=carrier).delete()
    return TrackingCourier.objects.filter(user=user, marketplace=marketplace).count()


def name_tokens(name) -> set:
    return {t for t in re.findall(r'[a-z]+', (name or '').lower()) if len(t) > 1}


def names_differ(ship_name, customer) -> bool:
    """True only when both names are known and they do not share their words (middle names allowed)."""
    a, b = name_tokens(ship_name), name_tokens(customer)
    if not a or not b:
        return False
    small, big = (a, b) if len(a) <= len(b) else (b, a)
    return not small <= big
