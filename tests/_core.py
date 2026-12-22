"""Import the bridge client under one module name in every environment.

With Home Assistant installed, the client is a part of the integration
package. Without it, the client is imported on its own.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import homeassistant  # noqa: F401
except ImportError:
    sys.path.insert(0, str(ROOT / "custom_components" / "tado_lan"))
    import hap  # type: ignore[import-not-found]
    from hap import client as hap_client  # type: ignore[import-not-found]
else:
    from custom_components.tado_lan import hap
    from custom_components.tado_lan.hap import client as hap_client

__all__ = ["hap", "hap_client"]
