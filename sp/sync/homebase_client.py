from __future__ import annotations

from typing import Any

import httpx

from sp.logging_flags import log_enabled


_LOG_HOMEBASE = log_enabled("homebase_sync")
_ANSI_BLUE = "\033[94m"
_ANSI_RESET = "\033[0m"
_LARGE_OBJECT_BYTES = 8 * 1024**2
_UPLOAD_CHUNK_BYTES = 256 * 1024
_LARGE_OBJECT_TIMEOUT = 120.0
_UNCONDITIONAL = object()


def _log_client(message: str) -> None:
    if _LOG_HOMEBASE:
        print(f"{_ANSI_BLUE}[HomebaseClient] {message}{_ANSI_RESET}")


class HomebaseClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        vault_id: str,
        timeout: float = 30.0,
        local_ui_token: str = "",
        verify_ssl: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.vault_id = vault_id
        self.verify_ssl = bool(verify_ssl)
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if local_ui_token:
            headers["x-local-ui-token"] = local_ui_token
        self.client = httpx.Client(headers=headers, timeout=timeout, verify=self.verify_ssl)
        _log_client(
            f"init base_url={self.base_url} vault_id={self.vault_id} "
            f"auth={'yes' if bool(token) else 'no'} local_ui_token={'yes' if bool(local_ui_token) else 'no'} "
            f"verify_ssl={'yes' if self.verify_ssl else 'no'}"
        )

    def close(self) -> None:
        _log_client("close")
        self.client.close()

    def get_latest(self) -> dict[str, Any]:
        url = f"{self.base_url}/v1/homebase/{self.vault_id}/latest"
        _log_client(f"GET {url}")
        resp = self.client.get(url)
        _log_client(f"GET {url} -> {resp.status_code}")
        if resp.status_code == 404:
            _log_client("latest missing (404)")
            return {}
        resp.raise_for_status()
        payload = resp.json()
        checkpoint_id = payload.get("checkpoint_id") if isinstance(payload, dict) else None
        _log_client(f"latest checkpoint_id={checkpoint_id}")
        return payload if isinstance(payload, dict) else {}

    def put_latest(self, checkpoint_id: str, *, expected_checkpoint_id: str | None | object = _UNCONDITIONAL) -> None:
        url = f"{self.base_url}/v1/homebase/{self.vault_id}/latest"
        _log_client(f"PUT {url} checkpoint_id={checkpoint_id}")
        if expected_checkpoint_id is not _UNCONDITIONAL:
            response = self.client.put(url + "/cas", json={
                "checkpoint_id": checkpoint_id,
                "expected_checkpoint_id": expected_checkpoint_id or None,
            })
            if response.status_code != 404:
                response.raise_for_status()
                return
            # Maintain compatibility with older Homebase servers.
            if (self.get_latest().get("checkpoint_id") or None) != (expected_checkpoint_id or None):
                raise ValueError("Homebase changed before publication")
        resp = self.client.put(
            url,
            json={"checkpoint_id": checkpoint_id},
        )
        _log_client(f"PUT {url} -> {resp.status_code}")
        resp.raise_for_status()

    def get_manifest(self, manifest_id: str) -> bytes:
        url = f"{self.base_url}/v1/homebase/{self.vault_id}/manifests/{manifest_id}"
        _log_client(f"GET {url}")
        resp = self.client.get(url)
        _log_client(f"GET {url} -> {resp.status_code} bytes={len(resp.content)}")
        resp.raise_for_status()
        return resp.content

    def put_manifest(self, manifest_id: str, data: bytes) -> None:
        url = f"{self.base_url}/v1/homebase/{self.vault_id}/manifests/{manifest_id}"
        _log_client(f"PUT {url} bytes={len(data)}")
        resp = self.client.put(
            url,
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        _log_client(f"PUT {url} -> {resp.status_code}")
        if resp.status_code >= 400:
            _log_client(f"PUT {url} error_body={resp.text[:300]}")
        resp.raise_for_status()

    def has_object(self, object_id: str) -> bool:
        url = f"{self.base_url}/v1/homebase/{self.vault_id}/objects/{object_id}"
        resp = self.client.head(url)
        if resp.status_code == 404:
            _log_client(f"HEAD {url} -> 404 exists=False")
            return False
        resp.raise_for_status()
        exists = True
        _log_client(f"HEAD {url} -> {resp.status_code} exists={exists}")
        return exists

    def get_object(self, object_id: str) -> bytes:
        url = f"{self.base_url}/v1/homebase/{self.vault_id}/objects/{object_id}"
        _log_client(f"GET {url}")
        resp = self.client.get(url)
        _log_client(f"GET {url} -> {resp.status_code} bytes={len(resp.content)}")
        resp.raise_for_status()
        return resp.content

    def put_object(self, object_id: str, data: bytes) -> None:
        url = f"{self.base_url}/v1/homebase/{self.vault_id}/objects/{object_id}"
        size = len(data)
        _log_client(f"PUT {url} bytes={size}")
        headers = {"Content-Type": "application/octet-stream"}
        if size >= _LARGE_OBJECT_BYTES:
            headers["Content-Length"] = str(size)
            chunks = (data[offset:offset + _UPLOAD_CHUNK_BYTES]
                      for offset in range(0, size, _UPLOAD_CHUNK_BYTES))
            timeout = httpx.Timeout(self.client.timeout)
            if timeout.write is not None:
                timeout.write = max(timeout.write, _LARGE_OBJECT_TIMEOUT)
            if timeout.read is not None:
                timeout.read = max(timeout.read, _LARGE_OBJECT_TIMEOUT)
            resp = self.client.put(url, content=chunks, headers=headers, timeout=timeout)
        else:
            resp = self.client.put(url, content=data, headers=headers)
        _log_client(f"PUT {url} -> {resp.status_code}")
        if resp.status_code >= 400:
            _log_client(f"PUT {url} error_body={resp.text[:300]}")
        resp.raise_for_status()
