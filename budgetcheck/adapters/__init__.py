from .base import Outcome, Support, WalletAdapter
from .litd import LitdAccountAdapter
from .lnd import LndNoPolicyAdapter
from .nwc import NwcAlbyHubAdapter
from .mock import REGISTRY

# Live adapters make real regtest payments and need a running Polar network,
# so they run only when named with --adapter.
LIVE_REGISTRY = {cls.name: cls for cls in (LndNoPolicyAdapter, LitdAccountAdapter, NwcAlbyHubAdapter)}
ALL_ADAPTERS = {**REGISTRY, **LIVE_REGISTRY}

__all__ = ["Outcome", "Support", "WalletAdapter", "REGISTRY", "LIVE_REGISTRY", "ALL_ADAPTERS"]
