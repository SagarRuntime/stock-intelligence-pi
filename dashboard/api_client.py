"""Thin HTTP client used by the dashboard. The dashboard never talks to PostgreSQL directly, so
the DB credentials stay inside the backend/worker containers (least privilege)."""

from __future__ import annotations

from typing import Any

import httpx


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class ApiClient:
    def __init__(self, base_url: str, token: str | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self.token = token
        self._c = httpx.Client(base_url=base_url.rstrip("/"), timeout=20.0, transport=transport)

    def _req(self, method: str, path: str, **kw: Any) -> Any:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {"X-Local-Access": "1"}
        try:
            r = self._c.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise ApiError(0, f"API unreachable ({type(exc).__name__})") from None
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise ApiError(r.status_code, str(detail)[:300])
        if r.headers.get("content-type", "").startswith("text/csv"):
            return r.content
        return None if r.status_code == 204 else r.json()

    def login(self, username: str, password: str) -> dict[str, Any]:
        out = self._req("POST", "/api/auth/login", json={"username": username, "password": password})
        self.token = out["token"]
        return out

    def logout(self) -> None:
        self._req("POST", "/api/auth/logout")

    def get(self, path: str, **params: Any) -> Any:
        return self._req("GET", path, params={k: v for k, v in params.items() if v is not None})

    def post(self, path: str, body: dict | None = None) -> Any:
        return self._req("POST", path, json=body)

    def put(self, path: str, body: dict) -> Any:
        return self._req("PUT", path, json=body)

    def delete(self, path: str) -> Any:
        return self._req("DELETE", path)
