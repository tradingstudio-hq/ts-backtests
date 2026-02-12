"""TradingStudio API client for SQL query execution.

Usage:
    from ts_client import TradingStudio

    ts = TradingStudio(api_key="your_api_key")
    results = ts.query("SELECT symbol, piotroskiScore FROM scores WHERE piotroskiScore >= 7")
    print(results)  # list of dicts
"""

import os
import time
import json
import requests

DEFAULT_BASE_URL = "https://api.tradingstudio.finance/api/v1"
DEFAULT_POLL_INTERVAL = 2.0  # seconds
DEFAULT_TIMEOUT = 300  # seconds


class TradingStudioError(Exception):
    """Base exception for TradingStudio API errors."""
    pass


class QueryTimeoutError(TradingStudioError):
    pass


class QueryFailedError(TradingStudioError):
    pass


class TradingStudio:
    """Thin client for TradingStudio's SQL execution API.

    Args:
        api_key: Your API key (from tradingstudio.finance/settings/api-keys).
                 Falls back to TS_API_KEY environment variable.
        base_url: API base URL. Defaults to production.
    """

    def __init__(self, api_key=None, base_url=None):
        self.api_key = api_key or os.environ.get("TS_API_KEY")
        if not self.api_key:
            raise TradingStudioError(
                "No API key provided. Pass api_key= or set TS_API_KEY environment variable.\n"
                "Get your key at: https://tradingstudio.finance/settings/api-keys"
            )
        self.base_url = (base_url or os.environ.get("TS_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
        })

    def query(self, sql, timeout=DEFAULT_TIMEOUT, limit=100000, format="json", verbose=False):
        """Execute SQL and return results as a list of dicts.

        Args:
            sql: SQL query string.
            timeout: Max execution time in seconds.
            limit: Max rows to return.
            format: Output format (json, csv, parquet).
            verbose: Print progress messages.

        Returns:
            List of dicts (one per row) for JSON format.
            Raw text for CSV format.
            Raw bytes for parquet format.
        """
        task_id = self._submit(sql, timeout=timeout, limit=limit, format=format)
        if verbose:
            print(f"  Query submitted (task: {task_id[:8]}...)")

        task = self._poll(task_id, timeout=timeout, verbose=verbose)

        if task["status"] == "completed":
            return self._download(task, format=format)
        elif task["status"] in ("failed", "execution_timed_out", "wait_timed_out", "cancelled"):
            error_msg = task.get("error", task["status"])
            raise QueryFailedError(f"Query failed: {error_msg}")
        else:
            raise QueryTimeoutError(f"Query timed out after {timeout}s (status: {task['status']})")

    def _submit(self, sql, timeout=300, limit=100000, format="json"):
        """Submit a query and return the task ID."""
        resp = self.session.post(f"{self.base_url}/data-explorer/execute", json={
            "query": sql,
            "options": {
                "timeout": timeout,
                "limit": limit,
                "format": format,
            },
        })
        if resp.status_code == 429:
            raise TradingStudioError(f"Rate limited. Retry after {resp.headers.get('Retry-After', '60')}s")
        if resp.status_code not in (200, 201, 202):
            raise TradingStudioError(f"Submit failed ({resp.status_code}): {resp.text[:500]}")
        data = resp.json()
        return data.get("taskId") or resp.headers.get("X-Task-ID")

    def _poll(self, task_id, timeout=300, verbose=False):
        """Poll task status until completion or timeout."""
        deadline = time.time() + timeout + 30  # extra buffer for poll overhead
        while time.time() < deadline:
            resp = self.session.get(f"{self.base_url}/data-explorer/tasks/{task_id}")
            if resp.status_code != 200:
                raise TradingStudioError(f"Poll failed ({resp.status_code}): {resp.text[:500]}")
            task = resp.json()
            status = task.get("status", "unknown")

            if status in ("completed", "failed", "execution_timed_out", "wait_timed_out", "cancelled"):
                return task

            if verbose:
                print(f"  Status: {status}...")
            time.sleep(DEFAULT_POLL_INTERVAL)

        return {"status": "poll_timeout"}

    def _download(self, task, format="json"):
        """Download results from a completed task."""
        artifact_id = task.get("artifactId")
        data_url = task.get("dataUrl")

        if data_url:
            url = data_url if data_url.startswith("http") else f"{self.base_url}{data_url}"
        elif artifact_id:
            ext = {"json": "result.json", "csv": "result.csv", "parquet": "result.parquet"}
            url = f"{self.base_url}/data-explorer/artifacts/{artifact_id}/download/{ext.get(format, 'result.json')}"
        else:
            raise TradingStudioError("No artifact ID or data URL in completed task")

        resp = self.session.get(url)
        if resp.status_code != 200:
            # Might be a presigned URL response
            try:
                body = resp.json()
                if body.get("url"):
                    resp = requests.get(body["url"])
                elif not body.get("available"):
                    time.sleep(body.get("retryAfter", 5))
                    resp = self.session.get(url)
            except (json.JSONDecodeError, KeyError):
                pass

        if resp.status_code != 200:
            raise TradingStudioError(f"Download failed ({resp.status_code}): {resp.text[:500]}")

        if format == "json":
            data = resp.json()
            # Handle both array response and presigned URL response
            if isinstance(data, dict) and data.get("url"):
                resp = requests.get(data["url"])
                return resp.json()
            return data
        elif format == "csv":
            return resp.text
        else:
            return resp.content

    def query_saved(self, query_id, parameters=None, timeout=300, limit=100000):
        """Execute a saved query by ID.

        Args:
            query_id: The saved query ID (e.g., from a shared URL).
            parameters: Optional dict of parameter overrides.
            timeout: Max execution time.
            limit: Max rows.

        Returns:
            List of dicts.
        """
        body = {"options": {"timeout": timeout, "limit": limit}}
        if parameters:
            body["parameters"] = parameters

        resp = self.session.post(
            f"{self.base_url}/data-explorer/queries/{query_id}/execute",
            json=body,
        )
        if resp.status_code not in (200, 201, 202):
            raise TradingStudioError(f"Submit failed ({resp.status_code}): {resp.text[:500]}")
        task_id = resp.json().get("taskId") or resp.headers.get("X-Task-ID")

        task = self._poll(task_id, timeout=timeout)
        if task["status"] == "completed":
            return self._download(task)
        raise QueryFailedError(f"Saved query failed: {task.get('error', task['status'])}")
