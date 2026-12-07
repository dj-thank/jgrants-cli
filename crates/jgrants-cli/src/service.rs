use std::path::Path;

use chrono::{DateTime, SecondsFormat, Utc};
use serde_json::{json, Value};

use crate::client::{Client, SearchParams};
use crate::error::{AppError, Result};
use crate::files::{absolute_path, attachment_metadata, save_attachments, strip_attachment_data};

pub const SCHEMA_VERSION: &str = "1.0";
const API_DOCUMENTATION: &str = "https://developers.digital.go.jp/documents/jgrants/api/";

fn date(value: Option<&Value>) -> Option<DateTime<Utc>> {
    let text = value?.as_str()?;
    if let Ok(parsed) = DateTime::parse_from_rfc3339(text) {
        return Some(parsed.with_timezone(&Utc));
    }
    // The live v2 API also emits minute-precision dates, such as 2021-02-04T01:00Z.
    let bytes = text.as_bytes();
    if bytes.len() > 16
        && bytes.get(10) == Some(&b'T')
        && bytes.get(13) == Some(&b':')
        && matches!(bytes[16], b'Z' | b'+' | b'-')
        && text.is_char_boundary(16)
    {
        let normalized = format!("{}:00{}", &text[..16], &text[16..]);
        return DateTime::parse_from_rfc3339(&normalized)
            .ok()
            .map(|parsed| parsed.with_timezone(&Utc));
    }
    None
}

fn acceptance_status(period: &Value, now: DateTime<Utc>) -> &'static str {
    let start = date(period.get("acceptance_start_datetime"));
    let end = date(period.get("acceptance_end_datetime"));
    if matches!((start, end), (Some(start), Some(end)) if start > end) {
        "unknown"
    } else if end.is_some_and(|end| now > end) {
        "closed"
    } else if start.is_some_and(|start| now < start) {
        "upcoming"
    } else if start.is_some() && end.is_some() {
        "open"
    } else {
        "unknown"
    }
}

fn annotate_periods(subsidy: &Value, now: DateTime<Utc>) -> Result<Value> {
    attachment_metadata(subsidy)?;
    let mut result = strip_attachment_data(subsidy);
    if !result.is_object() {
        return Err(AppError::new(
            "INVALID_RESPONSE",
            "補助金情報はobjectである必要があります。",
            3,
        ));
    }
    let state = match result.get_mut("workflow") {
        Some(Value::Array(workflows)) if !workflows.is_empty() => {
            let mut states = Vec::with_capacity(workflows.len());
            for workflow in workflows {
                if !workflow.is_object() {
                    return Err(AppError::new(
                        "INVALID_RESPONSE",
                        "workflowに不正な項目が含まれています。",
                        3,
                    ));
                }
                let state = acceptance_status(workflow, now);
                workflow["computed_acceptance_status"] = json!(state);
                states.push(state);
            }
            if states.contains(&"open") {
                "open"
            } else if states.contains(&"unknown") {
                "unknown"
            } else if states.contains(&"upcoming") {
                "upcoming"
            } else {
                "closed"
            }
        }
        Some(value) if !value.is_null() && !value.is_array() => {
            return Err(AppError::new(
                "INVALID_RESPONSE",
                "workflowは配列またはnullである必要があります。",
                3,
            ));
        }
        _ => acceptance_status(&result, now),
    };
    result["computed_acceptance_status"] = json!(state);
    Ok(result)
}

fn provenance(client: &Client, path: &str, now: DateTime<Utc>) -> Value {
    json!({
        "name": "Jグランツ（jGrants）",
        "api_url": format!("{}/{}", client.base_url().trim_end_matches('/'), path.trim_start_matches('/')),
        "documentation_url": API_DOCUMENTATION,
        "retrieved_at": now.to_rfc3339_opts(SecondsFormat::Micros, false),
    })
}

/// Keep API date calculations separate from claims requiring current official
/// guidance and an applicant's circumstances. This metadata belongs to the CLI
/// envelope, not the API record, so it cannot be mistaken for a source field.
fn interpretation() -> Value {
    json!({
        "acceptance_basis": "api_procedure_dates",
        "new_application_status": "unverified",
        "eligibility_status": "unverified",
        "workflow_scope": "each_workflow_separately",
        "subsidy_status_scope": "summary_only",
    })
}

fn unpack(mut envelope: Value) -> Result<(Vec<Value>, Value)> {
    let object = envelope.as_object_mut().ok_or_else(|| {
        AppError::new(
            "INVALID_RESPONSE",
            "APIの応答はobjectである必要があります。",
            3,
        )
    })?;
    let rows = match object.remove("result") {
        Some(Value::Array(rows)) => rows,
        _ => {
            return Err(AppError::new(
                "INVALID_RESPONSE",
                "APIの応答にresult配列がありません。",
                3,
            ))
        }
    };
    Ok((rows, object.remove("metadata").unwrap_or_else(|| json!({}))))
}

pub fn search_result(client: &Client, params: SearchParams, limit: Option<usize>) -> Result<Value> {
    if limit == Some(0) {
        return Err(AppError::invalid("limitは1以上の整数で指定してください。"));
    }
    let params = params.normalized()?;
    let (rows, metadata) = unpack(client.search(&params)?)?;
    let now = Utc::now();
    let total_count = rows.len();
    let selected = rows.into_iter().take(limit.unwrap_or(usize::MAX));
    let subsidies = selected
        .map(|row| annotate_periods(&row, now))
        .collect::<Result<Vec<_>>>()?;
    Ok(json!({
        "schema_version": SCHEMA_VERSION,
        "total_count": total_count,
        "returned_count": subsidies.len(),
        "limited": subsidies.len() < total_count,
        "limit_scope": "local_output_only",
        "search_conditions": params.conditions(),
        "subsidies": subsidies,
        "metadata": metadata,
        "source": provenance(client, "v1/public/subsidies", now),
        "interpretation": interpretation(),
    }))
}

fn fetch_subsidy(client: &Client, subsidy_id: &str, version: u8) -> Result<Value> {
    let (mut rows, _) = unpack(client.detail(subsidy_id, version)?)?;
    if rows.is_empty() {
        return Err(AppError::new(
            "NOT_FOUND",
            "指定した補助金IDの詳細が見つかりません。",
            4,
        ));
    }
    if rows.len() != 1 || rows[0].get("id").and_then(Value::as_str) != Some(subsidy_id) {
        return Err(AppError::new(
            "INVALID_RESPONSE",
            "要求した補助金IDと詳細の応答が一致しません。",
            3,
        ));
    }
    Ok(rows.remove(0))
}

pub fn detail_result(client: &Client, subsidy_id: &str, version: u8) -> Result<Value> {
    let subsidy = fetch_subsidy(client, subsidy_id, version)?;
    let now = Utc::now();
    let attachments = attachment_metadata(&subsidy)?;
    Ok(json!({
        "schema_version": SCHEMA_VERSION,
        "api_version": version,
        "subsidy": annotate_periods(&subsidy, now)?,
        "attachments": attachments,
        "source": provenance(client, &format!("v{version}/public/subsidies/id/{subsidy_id}"), now),
        "interpretation": interpretation(),
    }))
}

pub fn files_result(
    client: &Client,
    subsidy_id: &str,
    output: &Path,
    version: u8,
    overwrite: bool,
    include_detail: bool,
) -> Result<Value> {
    let subsidy = fetch_subsidy(client, subsidy_id, version)?;
    let now = Utc::now();
    // The compatibility MCP tool needs both detail and saved files. Build the
    // optional sanitized detail before writing anything and use this single
    // response, avoiding a second request or mixing two API snapshots.
    let detail = if include_detail {
        Some(annotate_periods(&subsidy, now)?)
    } else {
        None
    };
    let directory = output.join(subsidy_id);
    let saved = save_attachments(&subsidy, &directory, overwrite)?;
    let absolute_directory = absolute_path(&directory)?;
    let mut result = json!({
        "schema_version": SCHEMA_VERSION,
        "subsidy_id": subsidy_id,
        "api_version": version,
        "save_directory": absolute_directory,
        "file_count": saved.len(),
        "files": saved,
        "source": provenance(client, &format!("v{version}/public/subsidies/id/{subsidy_id}"), now),
        "interpretation": interpretation(),
    });
    if let Some(detail) = detail {
        result["subsidy"] = detail;
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn now() -> DateTime<Utc> {
        DateTime::parse_from_rfc3339("2026-12-07T00:00:00+09:00")
            .unwrap()
            .with_timezone(&Utc)
    }

    #[test]
    fn statuses_require_complete_consistent_dates_to_call_open() {
        let cases = [
            (json!({}), "unknown"),
            (
                json!({"acceptance_end_datetime":"2027-01-01T00:00Z"}),
                "unknown",
            ),
            (
                json!({"acceptance_start_datetime":"2027-01-01T00:00Z"}),
                "upcoming",
            ),
            (
                json!({"acceptance_end_datetime":"2020-01-01T00:00Z"}),
                "closed",
            ),
            (
                json!({"acceptance_start_datetime":"2020-01-01T00:00Z", "acceptance_end_datetime":"2027-01-01T00:00Z"}),
                "open",
            ),
            (
                json!({"acceptance_start_datetime":"2028-01-01T00:00Z", "acceptance_end_datetime":"2027-01-01T00:00Z"}),
                "unknown",
            ),
            (
                json!({"acceptance_start_datetime":"2020-01-01T00:00:00", "acceptance_end_datetime":"2027-01-01T00:00Z"}),
                "unknown",
            ),
        ];
        for (value, expected) in cases {
            assert_eq!(acceptance_status(&value, now()), expected);
        }
    }

    #[test]
    fn minute_precision_and_offsets_are_understood() {
        assert_eq!(date(Some(&json!("2026-12-07T00:00+09:00"))), Some(now()));
        assert_eq!(date(Some(&json!("2026-12-06T15:00Z"))), Some(now()));
        assert_eq!(date(Some(&json!("not a date"))), None);
    }

    #[test]
    fn workflow_rounds_nulls_and_original_input_are_preserved() {
        let input = json!({"id":"a1", "granttype":null, "workflow":[
            {"id":"round1", "target_area_search":null, "acceptance_start_datetime":"2020-01-01T00:00Z", "acceptance_end_datetime":"2027-01-01T00:00Z"},
            {"id":"round2", "acceptance_start_datetime":"2028-01-01T00:00Z", "acceptance_end_datetime":"2029-01-01T00:00Z"}
        ]});
        let output = annotate_periods(&input, now()).unwrap();
        assert_eq!(output["workflow"].as_array().unwrap().len(), 2);
        assert_eq!(output["workflow"][0]["computed_acceptance_status"], "open");
        assert_eq!(
            output["workflow"][1]["computed_acceptance_status"],
            "upcoming"
        );
        assert_eq!(output["computed_acceptance_status"], "open");
        assert!(output["granttype"].is_null());
        assert!(output["workflow"][0]["target_area_search"].is_null());
        assert!(input.get("computed_acceptance_status").is_none());
    }

    #[test]
    fn invalid_workflows_are_not_silently_treated_as_open() {
        for workflow in [json!("invalid"), json!([null]), json!([1])] {
            let error = annotate_periods(&json!({"workflow":workflow}), now()).unwrap_err();
            assert_eq!(error.code, "INVALID_RESPONSE");
        }
    }
}
