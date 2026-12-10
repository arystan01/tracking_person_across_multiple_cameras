from __future__ import annotations

import hashlib
from functools import lru_cache
from urllib.parse import quote

import httpx

from javes_contracts import RoutingParamsResponse, SiteVersionResponse
from javes_routing.core.params import RoutingParams
from javes_contracts.trace import outbound_trace_headers

_MAX_CACHED_ASSET_BYTES = 8 * 1024 * 1024


class HttpSiteConfigClient:
    """Synchronous client used by Main Infra and the Routing service shell."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_s: float = 10.0,
        client: httpx.Client | None = None,
        default_params_version: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=timeout_s)
        self._headers = {"authorization": f"Bearer {token}"}
        self.default_params_version = default_params_version
        self._sites: dict[tuple[str, str], SiteVersionResponse] = {}
        self._params: dict[str, RoutingParamsResponse] = {}
        self._cached_floor_asset = lru_cache(maxsize=16)(self._fetch_floor_asset)

    def _request_headers(self) -> dict[str, str]:
        return {**self._headers, **outbound_trace_headers()}

    def site_snapshot(self, site_id: str, version: str) -> SiteVersionResponse:
        key = (site_id, version)
        if key not in self._sites:
            response = self._client.get(
                f"{self.base_url}/internal/v1/sites/{quote(site_id, safe='')}/versions/{quote(version, safe='')}",
                headers=self._request_headers(),
            )
            response.raise_for_status()
            snapshot = SiteVersionResponse.model_validate(response.json())
            if (snapshot.site_id, snapshot.version) != key:
                raise RuntimeError("Site Config returned a different immutable version")
            self._sites[key] = snapshot
        return self._sites[key].model_copy(deep=True)

    def params_snapshot(self, version: str) -> RoutingParamsResponse:
        if version not in self._params:
            response = self._client.get(
                f"{self.base_url}/internal/v1/routing-params/{quote(version, safe='')}",
                headers=self._request_headers(),
            )
            response.raise_for_status()
            self._params[version] = RoutingParamsResponse.model_validate(response.json())
        return self._params[version].model_copy(deep=True)

    def get_graph(self, site_id: str, version: str):
        return self.site_snapshot(site_id, version).graph

    def get_floor_assets(self, site_id: str, version: str) -> dict[str, bytes]:
        snapshot = self.site_snapshot(site_id, version)
        result: dict[str, bytes] = {}
        for item in snapshot.assets:
            fetch = (
                self._cached_floor_asset
                if item.size_bytes <= _MAX_CACHED_ASSET_BYTES
                else self._fetch_floor_asset
            )
            result[item.asset_id] = fetch(
                site_id, version, item.asset_id, item.size_bytes, item.sha256
            )
        return result

    def _fetch_floor_asset(
        self, site_id: str, version: str, asset_id: str, size_bytes: int, sha256: str
    ) -> bytes:
        response = self._client.get(
            f"{self.base_url}/internal/v1/sites/{quote(site_id, safe='')}/versions/{quote(version, safe='')}/assets/{quote(asset_id, safe='')}",
            headers=self._request_headers(),
        )
        response.raise_for_status()
        data = response.content
        if len(data) != size_bytes or hashlib.sha256(data).hexdigest() != sha256:
            raise RuntimeError("Site Config asset checksum mismatch")
        return data

    def get_params(self, version: str | None = None) -> RoutingParams:
        version = version or self.default_params_version
        if version is None:
            raise ValueError("an exact Routing params version is required")
        return RoutingParams.model_validate(self.params_snapshot(version).params)
