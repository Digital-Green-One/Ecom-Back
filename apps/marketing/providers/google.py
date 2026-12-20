"""Google (GA4 / Google Ads). Browser-side only for now: `server_side = False` makes the
dispatcher skip it. To add Measurement Protocol later: set `server_side = True`, a
`token_setting`, and implement `send_purchase`."""

import re

from apps.marketing.providers import Provider, register


class Google(Provider):
    key = "google"
    public_id_pattern = re.compile(r"^(G|AW)-[A-Za-z0-9]{4,20}$")
    public_id_hint = "a GA4 id like G-XXXXXXXXXX or a Google Ads id like AW-123456789"


register(Google())
