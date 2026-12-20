"""TikTok Pixel. Browser-side only for now (`server_side = False`); implement
`send_purchase` (Events API) and set `server_side = True` plus a `token_setting` to add it."""

import re

from apps.marketing.providers import Provider, register


class TikTok(Provider):
    key = "tiktok"
    public_id_pattern = re.compile(r"^[A-Za-z0-9]{8,30}$")
    public_id_hint = "letters and digits only (your TikTok Pixel id)"


register(TikTok())
