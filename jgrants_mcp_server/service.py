"""Transport-independent results shared by the command line and MCP adapters."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .client import JGrantsClient, JGrantsError
from .files import absolute_path, attachment_metadata, save_attachments, strip_attachment_data

SCHEMA_VERSION = "1.0"
API_DOCUMENTATION = "https://developers.digital.go.jp/documents/jgrants/api/"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _date(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def acceptance_status(period: dict[str, Any], now: datetime | None = None) -> str:
    """Never infer 'open' from a missing/malformed start date or an unparsed deadline."""
    now = now or utc_now()
    start = _date(period.get("acceptance_start_datetime"))
    end = _date(period.get("acceptance_end_datetime"))
    if start is not None and end is not None and start > end:
        return "unknown"
    if end is not None and now > end:
        return "closed"
    if start is not None and now < start:
        return "upcoming"
    if start is not None and end is not None:
        return "open"
    return "unknown"


def annotate_periods(subsidy: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Keep all original fields and add explicit calculated statuses per funding round."""
    now = now or utc_now()
    result = strip_attachment_data(subsidy)
    workflows = result.get("workflow")
    if isinstance(workflows, list) and workflows:
        if any(not isinstance(item, dict) for item in workflows):
            raise JGrantsError("INVALID_RESPONSE", "workflow に不正な項目が含まれています。")
        for workflow in workflows:
            workflow["computed_acceptance_status"] = acceptance_status(workflow, now)
        states = [item["computed_acceptance_status"] for item in workflows]
        result["computed_acceptance_status"] = (
            "open" if "open" in states else
            "unknown" if "unknown" in states else
            "upcoming" if "upcoming" in states else "closed"
        )
    elif workflows is not None and not isinstance(workflows, list):
        raise JGrantsError("INVALID_RESPONSE", "workflow は配列または null である必要があります。")
    else:
        result["computed_acceptance_status"] = acceptance_status(result, now)
    return result


def provenance(client: JGrantsClient, path: str, now: datetime) -> dict[str, Any]:
    return {
        "name": "Jグランツ（jGrants）",
        "api_url": f"{str(client.base_url).rstrip('/')}/{path.lstrip('/')}",
        "documentation_url": API_DOCUMENTATION,
        "retrieved_at": now.isoformat(),
    }


def search_result(
    client: JGrantsClient,
    keyword: str,
    *,
    limit: int | None = None,
    **conditions: Any,
) -> dict[str, Any]:
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise JGrantsError("INVALID_ARGUMENT", "limit は1以上の整数で指定してください。", exit_code=2)
    envelope = client.search(keyword, **conditions)
    now = utc_now()
    rows = envelope["result"]
    selected = rows if limit is None else rows[:limit]
    query = {"keyword": keyword.strip(), "acceptance": 1,
             "sort": "acceptance_end_datetime", "order": "ASC"}
    query.update({key: value.strip() if isinstance(value, str) else value
                  for key, value in conditions.items() if value is not None})
    query["order"] = str(query["order"]).upper()
    return {
        "schema_version": SCHEMA_VERSION,
        "total_count": len(rows),
        "returned_count": len(selected),
        "limited": len(selected) < len(rows),
        "limit_scope": "local_output_only",
        "search_conditions": query,
        "subsidies": [annotate_periods(item, now) for item in selected],
        "metadata": envelope.get("metadata", {}),
        "source": provenance(client, "v1/public/subsidies", now),
    }


def fetch_subsidy(client: JGrantsClient, subsidy_id: str, *, version: int = 2) -> dict[str, Any]:
    envelope = client.detail(subsidy_id, version=version)
    rows = envelope["result"]
    if not rows:
        raise JGrantsError("NOT_FOUND", "指定した補助金IDの詳細が見つかりません。", exit_code=4)
    if len(rows) != 1 or rows[0].get("id") != subsidy_id:
        raise JGrantsError("INVALID_RESPONSE", "要求した補助金IDと詳細の応答が一致しません。")
    return rows[0]


def detail_result(client: JGrantsClient, subsidy_id: str, *, version: int = 2) -> dict[str, Any]:
    subsidy = fetch_subsidy(client, subsidy_id, version=version)
    now = utc_now()
    return {
        "schema_version": SCHEMA_VERSION,
        "api_version": version,
        "subsidy": annotate_periods(subsidy, now),
        "attachments": attachment_metadata(subsidy),
        "source": provenance(client, f"v{version}/public/subsidies/id/{subsidy_id}", now),
    }


def files_result(
    client: JGrantsClient,
    subsidy_id: str,
    output: Path,
    *,
    version: int = 2,
    overwrite: bool = False,
) -> dict[str, Any]:
    directory = absolute_path(output / subsidy_id)
    subsidy = fetch_subsidy(client, subsidy_id, version=version)
    now = utc_now()
    saved = save_attachments(subsidy, directory, overwrite=overwrite)
    return {
        "schema_version": SCHEMA_VERSION,
        "subsidy_id": subsidy_id,
        "api_version": version,
        "save_directory": str(directory),
        "file_count": len(saved),
        "files": saved,
        "source": provenance(client, f"v{version}/public/subsidies/id/{subsidy_id}", now),
    }
