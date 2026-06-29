"""Anthropic Admin Usage & Cost API client.

Implements the read-only Admin reporting endpoints documented at
https://platform.claude.com/docs/en/manage-claude/usage-cost-api

Uses direct httpx calls (the official Python SDK doesn't cover Admin endpoints).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, AsyncGenerator, Optional

import httpx

logger = logging.getLogger(__name__)

ANTHROPIC_BASE_URL = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
USER_AGENT = "TokenMonitor/1.0 (https://token-tracker-83.preview.emergentagent.com)"


class AnthropicAdminError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class AnthropicAdminClient:
    """Minimal async client for the Admin Usage + Cost APIs."""

    def __init__(self, admin_key: str, timeout: float = 30.0):
        if not admin_key:
            raise ValueError("admin_key is required")
        self.admin_key = admin_key
        self._client = httpx.AsyncClient(
            base_url=ANTHROPIC_BASE_URL,
            timeout=httpx.Timeout(timeout),
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "AnthropicAdminClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    def _headers(self, beta: Optional[str] = None) -> dict[str, str]:
        h = {
            "anthropic-version": ANTHROPIC_VERSION,
            "x-api-key": self.admin_key,
            "User-Agent": USER_AGENT,
        }
        if beta:
            h["anthropic-beta"] = beta
        return h

    async def _get(self, path: str, params: dict | None = None, beta: str | None = None) -> dict:
        try:
            resp = await self._client.get(path, headers=self._headers(beta), params=params)
        except httpx.RequestError as e:
            raise AnthropicAdminError(0, f"Network error: {e}") from e
        if resp.status_code >= 400:
            detail = resp.text
            try:
                j = resp.json()
                detail = j.get("error", {}).get("message") or detail
            except Exception:
                pass
            raise AnthropicAdminError(resp.status_code, detail)
        return resp.json()

    # ------------------------------------------------------------------
    # Identity / metadata
    # ------------------------------------------------------------------
    async def whoami(self) -> dict:
        return await self._get("/v1/organizations/me")

    async def list_workspaces(self, limit: int = 100) -> dict:
        return await self._get("/v1/organizations/workspaces", params={"limit": limit})

    # ------------------------------------------------------------------
    # Usage report (paged generator)
    # ------------------------------------------------------------------
    async def iter_messages_usage(
        self,
        starting_at: str,
        ending_at: Optional[str] = None,
        bucket_width: str = "1d",
        limit: Optional[int] = None,
        group_by: Optional[list[str]] = None,
    ) -> AsyncGenerator[dict, None]:
        base_params: list[tuple[str, Any]] = [
            ("starting_at", starting_at),
            ("bucket_width", bucket_width),
        ]
        if ending_at:
            base_params.append(("ending_at", ending_at))
        if limit:
            base_params.append(("limit", limit))
        for gb in group_by or []:
            base_params.append(("group_by[]", gb))

        page_token: Optional[str] = None
        while True:
            params = list(base_params)
            if page_token:
                params.append(("page", page_token))
            data = await self._get("/v1/organizations/usage_report/messages", params=params)
            yield data
            if not data.get("has_more"):
                break
            page_token = data.get("next_page")
            if not page_token:
                break

    # ------------------------------------------------------------------
    # Cost report (paged generator)
    # ------------------------------------------------------------------
    async def iter_cost_report(
        self,
        starting_at: str,
        ending_at: Optional[str] = None,
        limit: Optional[int] = None,
        group_by: Optional[list[str]] = None,
    ) -> AsyncGenerator[dict, None]:
        base_params: list[tuple[str, Any]] = [
            ("starting_at", starting_at),
            ("bucket_width", "1d"),
        ]
        if ending_at:
            base_params.append(("ending_at", ending_at))
        if limit:
            base_params.append(("limit", limit))
        for gb in group_by or []:
            base_params.append(("group_by[]", gb))

        page_token: Optional[str] = None
        while True:
            params = list(base_params)
            if page_token:
                params.append(("page", page_token))
            data = await self._get("/v1/organizations/cost_report", params=params)
            yield data
            if not data.get("has_more"):
                break
            page_token = data.get("next_page")
            if not page_token:
                break


def _safe_dt(s: Any) -> Optional[str]:
    if not s:
        return None
    try:
        if isinstance(s, datetime):
            return s.isoformat()
        # already iso
        return str(s)
    except Exception:
        return None


async def collect_usage(client: AnthropicAdminClient, start: str, end: str) -> list[dict]:
    """Pull every usage bucket in [start, end] and flatten to row docs."""
    rows: list[dict] = []
    async for page in client.iter_messages_usage(
        starting_at=start,
        ending_at=end,
        bucket_width="1d",
        group_by=["workspace_id", "model"],
    ):
        for bucket in page.get("data") or page.get("buckets") or []:
            bstart = _safe_dt(bucket.get("starting_at") or bucket.get("start_time"))
            bend = _safe_dt(bucket.get("ending_at") or bucket.get("end_time"))
            for item in bucket.get("results") or bucket.get("items") or []:
                rows.append(
                    {
                        "bucket_start": bstart,
                        "bucket_end": bend,
                        "bucket_width": "1d",
                        "workspace_id": item.get("workspace_id"),
                        "model": item.get("model"),
                        "service_tier": item.get("service_tier"),
                        "context_window": item.get("context_window"),
                        "inference_geo": item.get("inference_geo"),
                        "uncached_input_tokens": item.get("uncached_input_tokens") or item.get("input_tokens", 0),
                        "output_tokens": item.get("output_tokens", 0),
                        "cache_read_input_tokens": item.get("cache_read_input_tokens", 0),
                        "cache_creation_input_tokens": item.get("cache_creation_input_tokens", 0),
                        "raw": item,
                    }
                )
    return rows


async def collect_cost(client: AnthropicAdminClient, start: str, end: str) -> list[dict]:
    rows: list[dict] = []
    async for page in client.iter_cost_report(
        starting_at=start,
        ending_at=end,
        group_by=["workspace_id", "description"],
    ):
        for bucket in page.get("data") or page.get("buckets") or []:
            bstart = _safe_dt(bucket.get("starting_at") or bucket.get("start_time"))
            bend = _safe_dt(bucket.get("ending_at") or bucket.get("end_time"))
            for item in bucket.get("results") or bucket.get("items") or []:
                amount = (
                    item.get("amount")
                    or item.get("amount_usd")
                    or item.get("cost")
                    or 0
                )
                # Anthropic may return amount as {"value": "1.23", "currency": "USD"}
                if isinstance(amount, dict):
                    amount = float(amount.get("value", 0))
                rows.append(
                    {
                        "bucket_start": bstart,
                        "bucket_end": bend,
                        "bucket_width": "1d",
                        "workspace_id": item.get("workspace_id"),
                        "description": item.get("description"),
                        "model": item.get("model"),
                        "amount_usd": float(amount or 0),
                        "raw": item,
                    }
                )
    return rows


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 12:
        return key[:4] + "…"
    return key[:14] + "…" + key[-4:]
