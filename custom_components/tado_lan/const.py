"""Constants of the Tado LAN integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "tado_lan"

CONF_PAIRING: Final = "pairing"
CONF_SETUP_CODE: Final = "setup_code"
CONF_STORE_SETUP_CODE: Final = "store_setup_code"
CONF_BRIDGE_NAME: Final = "bridge_name"
CONF_POLL_INTERVAL: Final = "poll_interval"

DEFAULT_POLL_INTERVAL: Final = 60
MIN_POLL_INTERVAL: Final = 15
MAX_POLL_INTERVAL: Final = 600

# Time to wait for the bridge when Home Assistant starts. The entry loads
# also when the bridge does not answer; the link is then made in the background.
FIRST_CONNECT_TIMEOUT: Final = 10.0

# A bridge that is still starting may refuse a pairing for a moment. The
# repair issue comes only when the refusal lasts.
REJECTED_ISSUE_DELAY: Final = 300.0

ISSUE_REJECTED: Final = "bridge_rejects_pairing"
