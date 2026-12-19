from typing import Any

import httpx

from stillalive.adapters.atlas import AtlasAdapter
from stillalive.adapters.base import Adapter
from stillalive.adapters.neon import NeonAdapter
from stillalive.adapters.qdrant import QdrantAdapter
from stillalive.adapters.railway import RailwayAdapter
from stillalive.adapters.render import RenderAdapter
from stillalive.adapters.supabase import SupabaseAdapter

ADAPTERS: dict[str, type[Adapter]] = {
    cls.provider: cls
    for cls in (RenderAdapter, SupabaseAdapter, QdrantAdapter, RailwayAdapter, AtlasAdapter, NeonAdapter)
}


def adapter_for(provider: str, credential: dict[str, Any], http: httpx.Client | None = None) -> Adapter:
    try:
        cls = ADAPTERS[provider]
    except KeyError as exc:
        raise ValueError(f"no adapter for provider '{provider}'") from exc
    return cls(credential, http=http)
