//! Bounded synchronous access to the public API, without a server process.
//!
//! Errors intentionally omit upstream response bodies, URLs, credentials, and
//! the underlying HTTP library's diagnostic strings.

use std::env;
use std::ffi::OsString;
use std::fs;
use std::io::{self, Read};
use std::path::PathBuf;
use std::thread;
use std::time::{Duration, Instant, SystemTime};

use reqwest::blocking::{Client as HttpClient, ClientBuilder, Response};
use reqwest::header::{HeaderMap, HeaderValue, ACCEPT, CONTENT_LENGTH, RETRY_AFTER};
use reqwest::{Certificate, NoProxy, Proxy};
use serde::Serialize;
use serde_json::{json, Value};
use url::Url;

use crate::error::{AppError, Result};

pub const API_ROOT: &str = "https://api.jgrants-portal.go.jp/exp";
pub const MAX_RESPONSE_BYTES: usize = 64 * 1024 * 1024;
const MAX_RETRY_AFTER: f64 = 5.0;
const MIN_RETRY_DELAY: f64 = 0.2;

#[derive(Clone, Debug)]
pub struct ClientConfig {
    pub base_url: String,
    pub timeout: f64,
    pub retries: u8,
}

impl Default for ClientConfig {
    fn default() -> Self {
        Self {
            base_url: API_ROOT.into(),
            timeout: 30.0,
            retries: 2,
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct SearchParams {
    pub keyword: String,
    pub acceptance: u8,
    pub sort: String,
    pub order: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_area_search: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub industry: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub use_purpose: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_number_of_employees: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub institution_name: Option<String>,
}

impl SearchParams {
    pub fn normalized(mut self) -> Result<Self> {
        self.keyword = self.keyword.trim().to_owned();
        if !(2..=255).contains(&self.keyword.chars().count()) {
            return Err(AppError::invalid(
                "keyword must contain between 2 and 255 characters.",
            ));
        }
        if self.acceptance > 1 {
            return Err(AppError::invalid("acceptance must be 0 or 1."));
        }
        if !matches!(
            self.sort.as_str(),
            "created_date" | "acceptance_start_datetime" | "acceptance_end_datetime"
        ) {
            return Err(AppError::invalid(
                "sort must be created_date, acceptance_start_datetime, or acceptance_end_datetime.",
            ));
        }
        self.order = self.order.to_ascii_uppercase();
        if !matches!(self.order.as_str(), "ASC" | "DESC") {
            return Err(AppError::invalid("order must be ASC or DESC."));
        }
        for (name, value) in [
            ("target_area_search", &mut self.target_area_search),
            ("industry", &mut self.industry),
            ("use_purpose", &mut self.use_purpose),
            (
                "target_number_of_employees",
                &mut self.target_number_of_employees,
            ),
            ("institution_name", &mut self.institution_name),
        ] {
            if let Some(raw) = value {
                let trimmed = raw.trim();
                if trimmed.is_empty() {
                    return Err(AppError::invalid(format!(
                        "{name} must be a non-empty string when supplied."
                    )));
                }
                *raw = trimmed.to_owned();
            }
        }
        Ok(self)
    }

    /// Call after `normalized` to describe the values actually sent to the API.
    pub fn conditions(&self) -> Value {
        let mut result = json!({
            "keyword": self.keyword,
            "acceptance": self.acceptance,
            "sort": self.sort,
            "order": self.order,
        });
        for (name, value) in [
            ("target_area_search", &self.target_area_search),
            ("industry", &self.industry),
            ("use_purpose", &self.use_purpose),
            (
                "target_number_of_employees",
                &self.target_number_of_employees,
            ),
            ("institution_name", &self.institution_name),
        ] {
            if let Some(value) = value {
                result[name] = Value::String(value.clone());
            }
        }
        result
    }
}

#[derive(Clone)]
pub struct Client {
    http: HttpClient,
    base_url: String,
    request_root: Url,
    retries: u8,
    response_limit: usize,
}

impl std::fmt::Debug for Client {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("Client")
            .field("base_url", &self.base_url)
            .field("retries", &self.retries)
            .finish_non_exhaustive()
    }
}

/// An explicit snapshot keeps proxy validation deterministic and lets tests
/// exercise the real proxy machinery without changing process-global env vars.
#[derive(Default)]
struct Environment {
    http_proxy: Option<String>,
    https_proxy: Option<String>,
    all_proxy: Option<String>,
    no_proxy: Option<String>,
    cert_file: Option<PathBuf>,
    cert_dirs: Option<OsString>,
}

impl Environment {
    fn read() -> Result<Self> {
        let http_proxy =
            if env::var_os("REQUEST_METHOD").is_some() && env::var_os("http_proxy").is_none() {
                // As in urllib/HTTPX, ignore CGI's ambiguous HTTP_PROXY variable.
                None
            } else {
                proxy_environment("http_proxy", "HTTP_PROXY")?
            };
        Ok(Self {
            http_proxy,
            https_proxy: proxy_environment("https_proxy", "HTTPS_PROXY")?,
            all_proxy: proxy_environment("all_proxy", "ALL_PROXY")?,
            no_proxy: proxy_environment("no_proxy", "NO_PROXY")?,
            cert_file: env::var_os("SSL_CERT_FILE").map(PathBuf::from),
            cert_dirs: env::var_os("SSL_CERT_DIR"),
        })
    }
}

fn proxy_environment(lower: &str, upper: &str) -> Result<Option<String>> {
    let Some(value) = env::var_os(lower).or_else(|| env::var_os(upper)) else {
        return Ok(None);
    };
    let value = value.into_string().map_err(|_| configuration_error())?;
    let value = value.trim();
    Ok((!value.is_empty()).then(|| value.to_owned()))
}

fn configuration_error() -> AppError {
    AppError::invalid(
        "Could not initialize HTTP configuration. Check proxy and TLS certificate settings.",
    )
}

fn validate_tls_environment(environment: &Environment) -> Result<()> {
    if let Some(path) = &environment.cert_file {
        let contents = fs::read(path).map_err(|_| configuration_error())?;
        let certificates =
            Certificate::from_pem_bundle(&contents).map_err(|_| configuration_error())?;
        if certificates.is_empty() {
            return Err(configuration_error());
        }
    }
    if let Some(raw) = &environment.cert_dirs {
        for path in env::split_paths(raw) {
            // Validate lookup failures before the TLS loader can skip them.
            fs::read_dir(path).map_err(|_| configuration_error())?;
        }
    }
    Ok(())
}

fn proxy_url(raw: &str) -> Result<Url> {
    let normalized = if raw.contains("://") {
        raw.to_owned()
    } else {
        format!("http://{raw}")
    };
    let url = Url::parse(&normalized).map_err(|_| configuration_error())?;
    if !matches!(url.scheme(), "http" | "https" | "socks5" | "socks5h")
        || url.host_str().is_none()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err(configuration_error());
    }
    Ok(url)
}

fn configure_proxies(
    mut builder: ClientBuilder,
    environment: &Environment,
) -> Result<ClientBuilder> {
    builder = builder.no_proxy();
    let exclusions = environment
        .no_proxy
        .as_deref()
        .and_then(NoProxy::from_string);
    // Scheme-specific rules take precedence over the fallback ALL_PROXY rule.
    if let Some(value) = &environment.https_proxy {
        let proxy = Proxy::https(proxy_url(value)?).map_err(|_| configuration_error())?;
        builder = builder.proxy(proxy.no_proxy(exclusions.clone()));
    }
    if let Some(value) = &environment.http_proxy {
        let proxy = Proxy::http(proxy_url(value)?).map_err(|_| configuration_error())?;
        builder = builder.proxy(proxy.no_proxy(exclusions.clone()));
    }
    if let Some(value) = &environment.all_proxy {
        let proxy = Proxy::all(proxy_url(value)?).map_err(|_| configuration_error())?;
        builder = builder.proxy(proxy.no_proxy(exclusions));
    }
    Ok(builder)
}

impl Client {
    pub fn new(config: ClientConfig) -> Result<Self> {
        Self::with_environment(config, &Environment::read()?)
    }

    fn with_environment(config: ClientConfig, environment: &Environment) -> Result<Self> {
        let url = Url::parse(&config.base_url)
            .map_err(|_| AppError::invalid("base_url must be an HTTP or HTTPS URL."))?;
        if !matches!(url.scheme(), "http" | "https")
            || url.host_str().is_none()
            || !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
        {
            return Err(AppError::invalid(
                "base_url must have an HTTP(S) host and no credentials, query, or fragment.",
            ));
        }
        if !config.timeout.is_finite() || config.timeout <= 0.0 {
            return Err(AppError::invalid(
                "timeout must be a positive finite number.",
            ));
        }
        let timeout = Duration::try_from_secs_f64(config.timeout)
            .map_err(|_| AppError::invalid("timeout must be a positive finite number."))?;
        if timeout.is_zero() {
            return Err(AppError::invalid(
                "timeout is below the supported timer resolution.",
            ));
        }
        if Instant::now().checked_add(timeout).is_none() {
            return Err(AppError::invalid(
                "timeout is outside the supported timer range.",
            ));
        }
        if config.retries > 5 {
            return Err(AppError::invalid(
                "retries must be an integer between 0 and 5.",
            ));
        }
        validate_tls_environment(environment)?;
        let base_url = url.as_str().trim_end_matches('/').to_owned();
        let request_root = Url::parse(&format!("{base_url}/"))
            .map_err(|_| AppError::invalid("base_url must be an HTTP or HTTPS URL."))?;
        let mut headers = HeaderMap::new();
        headers.insert(ACCEPT, HeaderValue::from_static("application/json"));
        let builder = HttpClient::builder()
            .use_rustls_tls()
            .timeout(timeout)
            .connect_timeout(timeout)
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .default_headers(headers)
            .user_agent("jgrants-cli/0.3.0")
            .gzip(true);
        let http = configure_proxies(builder, environment)?
            .build()
            .map_err(|_| configuration_error())?;
        Ok(Self {
            http,
            base_url,
            request_root,
            retries: config.retries,
            response_limit: MAX_RESPONSE_BYTES,
        })
    }

    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    pub fn search(&self, parameters: &SearchParams) -> Result<Value> {
        let parameters = parameters.clone().normalized()?;
        self.get("v1/public/subsidies", Some(&parameters))
    }

    pub fn detail(&self, id: &str, version: u8) -> Result<Value> {
        if id.is_empty()
            || id.len() > 18
            || !id
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
        {
            return Err(AppError::invalid(
                "subsidy_id must be 1 to 18 ASCII letters, digits, underscores, or hyphens.",
            ));
        }
        if !matches!(version, 1 | 2) {
            return Err(AppError::invalid("version must be 1 or 2."));
        }
        self.get(&format!("v{version}/public/subsidies/id/{id}"), None)
    }

    fn get(&self, path: &str, parameters: Option<&SearchParams>) -> Result<Value> {
        let url = self
            .request_root
            .join(path)
            .map_err(|_| configuration_error())?;
        for attempt in 0..=self.retries {
            match self.attempt(&url, parameters) {
                Ok(value) => return Ok(value),
                Err(failure) => {
                    if failure.error.retryable && attempt < self.retries {
                        if let Some(delay) =
                            retry_delay(attempt, failure.retry_after.as_deref(), SystemTime::now())
                        {
                            thread::sleep(delay);
                            continue;
                        }
                    }
                    return Err(failure.error);
                }
            }
        }
        Err(AppError::new(
            "NETWORK_ERROR",
            "JGrants API request failed.",
            3,
        ))
    }

    fn attempt(
        &self,
        url: &Url,
        parameters: Option<&SearchParams>,
    ) -> std::result::Result<Value, Failure> {
        let mut request = self.http.get(url.clone());
        if let Some(parameters) = parameters {
            request = request.query(parameters);
        }
        let mut response = request
            .send()
            .map_err(|error| Failure::from(http_error(&error)))?;
        let status = response.status();
        if !status.is_success() {
            let mut error = AppError::new(
                "HTTP_ERROR",
                format!("JGrants API returned HTTP {}.", status.as_u16()),
                3,
            );
            error.status_code = Some(status.as_u16());
            error.retryable = matches!(status.as_u16(), 429 | 502 | 503 | 504);
            let retry_after = response
                .headers()
                .get(RETRY_AFTER)
                .and_then(|value| value.to_str().ok())
                .map(str::to_owned);
            return Err(Failure { error, retry_after });
        }
        read_envelope(&mut response, self.response_limit).map_err(Failure::from)
    }
}

struct Failure {
    error: AppError,
    retry_after: Option<String>,
}

impl From<AppError> for Failure {
    fn from(error: AppError) -> Self {
        Self {
            error,
            retry_after: None,
        }
    }
}

fn retry_delay(attempt: u8, retry_after: Option<&str>, now: SystemTime) -> Option<Duration> {
    if let Some(raw) = retry_after {
        let seconds = raw
            .parse::<f64>()
            .ok()
            .filter(|value| value.is_finite())
            .or_else(|| {
                httpdate::parse_http_date(raw)
                    .ok()
                    .map(|date| date.duration_since(now).unwrap_or_default().as_secs_f64())
            });
        if let Some(seconds) = seconds {
            if seconds > MAX_RETRY_AFTER {
                // Do not shorten the API's requested delay and retry too early.
                return None;
            }
            return Some(Duration::from_secs_f64(seconds.max(MIN_RETRY_DELAY)));
        }
    }
    Some(Duration::from_secs_f64(
        (0.5 * 2f64.powi(i32::from(attempt))).min(MAX_RETRY_AFTER),
    ))
}

fn transient(code: &str, message: &str) -> AppError {
    let mut error = AppError::new(code, message, 3);
    error.retryable = true;
    error
}

fn http_error(error: &reqwest::Error) -> AppError {
    if error.is_timeout() {
        transient("TIMEOUT", "JGrants API request timed out.")
    } else if error.is_builder() {
        configuration_error()
    } else if error.is_connect() || error.is_request() || error.is_body() {
        transient("NETWORK_ERROR", "Could not connect to the JGrants API.")
    } else if error.is_decode() {
        AppError::new(
            "INVALID_RESPONSE",
            "JGrants API returned an invalid response encoding.",
            3,
        )
    } else {
        AppError::new("NETWORK_ERROR", "JGrants API request failed.", 3)
    }
}

fn body_error(error: &io::Error) -> AppError {
    let wrapped = error
        .get_ref()
        .and_then(|inner| inner.downcast_ref::<reqwest::Error>());
    if wrapped.is_some_and(reqwest::Error::is_timeout) {
        return transient("TIMEOUT", "JGrants API request timed out.");
    }
    // reqwest's blocking adapter wraps a decompressor's InvalidData inside a
    // Body error and then an io::Error. Inspect typed causes before classifying
    // generic body failures as transient network errors. Never inspect or
    // return their diagnostic strings, which can contain sensitive context.
    let mut cause: Option<&(dyn std::error::Error + 'static)> = Some(error);
    while let Some(current) = cause {
        if current
            .downcast_ref::<io::Error>()
            .is_some_and(|error| error.kind() == io::ErrorKind::InvalidData)
        {
            return AppError::new(
                "INVALID_RESPONSE",
                "JGrants API returned an invalid response encoding.",
                3,
            );
        }
        cause = current.source();
    }
    if let Some(inner) = wrapped {
        return http_error(inner);
    }
    match error.kind() {
        io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock => {
            transient("TIMEOUT", "JGrants API request timed out.")
        }
        io::ErrorKind::InvalidData => AppError::new(
            "INVALID_RESPONSE",
            "JGrants API returned an invalid response encoding.",
            3,
        ),
        _ => transient("NETWORK_ERROR", "Could not read the JGrants API response."),
    }
}

fn too_large() -> AppError {
    AppError::new(
        "RESPONSE_TOO_LARGE",
        "JGrants API response exceeds the 64 MiB limit.",
        3,
    )
}

fn read_envelope(response: &mut Response, limit: usize) -> Result<Value> {
    let declared = response
        .headers()
        .get(CONTENT_LENGTH)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.parse::<u64>().ok());
    if declared.is_some_and(|size| size > limit as u64) {
        return Err(too_large());
    }
    // reqwest's gzip decoder removes Content-Length and yields decoded bytes.
    // The stream limit therefore also applies to compressed API responses.
    let capacity = declared.unwrap_or(8192).min(limit as u64) as usize;
    let mut body = Vec::with_capacity(capacity);
    response
        .take(limit as u64 + 1)
        .read_to_end(&mut body)
        .map_err(|error| body_error(&error))?;
    if body.len() > limit {
        return Err(too_large());
    }
    let bytes = body.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(&body);
    let envelope: Value = serde_json::from_slice(bytes)
        .map_err(|_| AppError::new("INVALID_RESPONSE", "JGrants API returned invalid JSON.", 3))?;
    let valid = envelope.as_object().is_some_and(|object| {
        object
            .get("result")
            .and_then(Value::as_array)
            .is_some_and(|items| items.iter().all(Value::is_object))
            && !object.get("error").is_some_and(json_truthy)
    });
    if !valid {
        return Err(AppError::new(
            "INVALID_RESPONSE",
            "JGrants API response must contain a result array of objects.",
            3,
        ));
    }
    Ok(envelope)
}

fn json_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64() != Some(0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::net::TcpListener;
    use std::sync::mpsc;
    use tiny_http::{Header, Response as ServerResponse, Server, StatusCode};

    fn parameters() -> SearchParams {
        SearchParams {
            keyword: "研究開発".into(),
            acceptance: 1,
            sort: "acceptance_end_datetime".into(),
            order: "ASC".into(),
            target_area_search: None,
            industry: None,
            use_purpose: None,
            target_number_of_employees: None,
            institution_name: None,
        }
    }

    fn test_client(base_url: String, retries: u8) -> Client {
        Client::with_environment(
            ClientConfig {
                base_url,
                timeout: 2.0,
                retries,
            },
            &Environment::default(),
        )
        .unwrap()
    }

    type Reply = (u16, Vec<(&'static str, &'static str)>, Vec<u8>);

    fn server(replies: Vec<Reply>) -> (String, mpsc::Receiver<String>, thread::JoinHandle<()>) {
        let server = Server::http("127.0.0.1:0").unwrap();
        let address = format!("http://{}/exp", server.server_addr());
        let (sender, receiver) = mpsc::channel();
        let handle = thread::spawn(move || {
            for (status, headers, body) in replies {
                let request = server
                    .recv_timeout(Duration::from_secs(3))
                    .unwrap()
                    .expect("expected request");
                let _ = sender.send(request.url().to_owned());
                let mut response =
                    ServerResponse::from_data(body).with_status_code(StatusCode(status));
                for (name, value) in headers {
                    response.add_header(Header::from_bytes(name, value).unwrap());
                }
                request.respond(response).unwrap();
            }
        });
        (address, receiver, handle)
    }

    #[test]
    fn search_normalization_keeps_unicode_and_optional_conditions() {
        let mut params = parameters();
        params.keyword = "  研究開発  ".into();
        params.order = "desc".into();
        params.institution_name = Some("  制度名  ".into());
        let params = params.normalized().unwrap();
        assert_eq!(params.conditions()["keyword"], "研究開発");
        assert_eq!(params.conditions()["order"], "DESC");
        assert_eq!(params.conditions()["institution_name"], "制度名");
        assert!(params.conditions().get("industry").is_none());
        for keyword in ["", "a", " a "] {
            let mut invalid = parameters();
            invalid.keyword = keyword.into();
            assert_eq!(invalid.normalized().unwrap_err().exit_code, 2);
        }
        let mut invalid = parameters();
        invalid.keyword = "あ".repeat(256);
        assert!(invalid.normalized().is_err());
        let mut valid = parameters();
        valid.keyword = "あ".repeat(255);
        assert!(valid.normalized().is_ok());
    }

    #[test]
    fn invalid_filters_are_rejected_before_network() {
        let mut p = parameters();
        p.acceptance = 2;
        assert!(p.normalized().is_err());
        let mut p = parameters();
        p.order = "invalid".into();
        assert!(p.normalized().is_err());
        let mut p = parameters();
        p.sort = "invalid".into();
        assert!(p.normalized().is_err());
        let mut p = parameters();
        p.industry = Some(" ".into());
        assert!(p.normalized().is_err());
    }

    #[test]
    fn search_sends_required_parameters_and_returns_the_envelope() {
        let body = br#"{"metadata":{"resultset":{"count":0}},"result":[]}"#.to_vec();
        let (url, requests, handle) = server(vec![(200, vec![], body)]);
        let client = test_client(url, 0);
        let mut params = parameters();
        params.target_area_search = Some("東京都".into());
        params.institution_name = Some("制度名".into());
        let result = client.search(&params).unwrap();
        assert_eq!(result["result"], json!([]));
        assert_eq!(result["metadata"]["resultset"]["count"], 0);
        let requested = requests.recv().unwrap();
        let url = Url::parse(&format!("http://localhost{requested}")).unwrap();
        let query: std::collections::HashMap<_, _> = url.query_pairs().into_owned().collect();
        assert_eq!(url.path(), "/exp/v1/public/subsidies");
        assert_eq!(query["keyword"], "研究開発");
        assert_eq!(query["acceptance"], "1");
        assert_eq!(query["order"], "ASC");
        assert_eq!(query["sort"], "acceptance_end_datetime");
        assert_eq!(query["target_area_search"], "東京都");
        assert_eq!(query["institution_name"], "制度名");
        handle.join().unwrap();
    }

    #[test]
    fn detail_selects_versions_without_a_fallback() {
        let (url, requests, handle) = server(vec![
            (
                200,
                vec![],
                br#"{"result":[{"id":"abc","workflow":[{"target_area_search":null}]}]}"#.to_vec(),
            ),
            (404, vec![], b"private response body".to_vec()),
        ]);
        let client = test_client(url, 2);
        assert!(
            client.detail("abc", 2).unwrap()["result"][0]["workflow"][0]["target_area_search"]
                .is_null()
        );
        let error = client.detail("abc", 1).unwrap_err();
        assert_eq!(error.status_code, Some(404));
        assert!(!error.retryable);
        assert!(!error.message.contains("private"));
        assert_eq!(requests.recv().unwrap(), "/exp/v2/public/subsidies/id/abc");
        assert_eq!(requests.recv().unwrap(), "/exp/v1/public/subsidies/id/abc");
        handle.join().unwrap();
    }

    #[test]
    fn invalid_ids_and_versions_do_not_make_requests() {
        let client = test_client("http://127.0.0.1:9/exp".into(), 0);
        for id in [
            "",
            "../secret",
            "a/b",
            "a\\b",
            "%2e%2e",
            ".",
            "a?token=x",
            "あ",
            "1234567890123456789",
        ] {
            assert_eq!(client.detail(id, 2).unwrap_err().code, "INVALID_ARGUMENT");
        }
        assert_eq!(
            client.detail("abc", 3).unwrap_err().code,
            "INVALID_ARGUMENT"
        );
    }

    #[test]
    fn malformed_envelopes_are_not_empty_successes() {
        for body in [
            "{}",
            "[]",
            "{\"result\":null}",
            "{\"result\":{}}",
            "{\"result\":[1]}",
            "{\"result\":[],\"error\":\"private\"}",
            "<html>private</html>",
            "{\"result\":[],\"x\":NaN}",
            "{\"result\":[],\"x\":1e400}",
            r#"{"result":[{"title":"\ud800"}]}"#,
            r#"{"result":[],"metadata":{"\udfff":"private"}}"#,
        ] {
            let (url, _, handle) = server(vec![(200, vec![], body.as_bytes().to_vec())]);
            let error = test_client(url, 0).search(&parameters()).unwrap_err();
            assert_eq!(error.code, "INVALID_RESPONSE");
            assert!(!error.message.contains("private"));
            handle.join().unwrap();
        }
    }

    #[test]
    fn excessive_json_nesting_is_rejected_before_service_processing() {
        let body = format!(
            "{{\"result\":[{{\"extra\":{}0{}}}]}}",
            "[".repeat(500),
            "]".repeat(500)
        );
        let (url, _, handle) = server(vec![(200, vec![], body.into_bytes())]);
        let error = test_client(url, 0).search(&parameters()).unwrap_err();
        assert_eq!(error.code, "INVALID_RESPONSE");
        assert!(!error.retryable);
        handle.join().unwrap();
    }

    #[test]
    fn transient_status_is_retried_but_redirect_is_not_followed() {
        let (url, requests, handle) = server(vec![
            (503, vec![("Retry-After", "0")], vec![]),
            (200, vec![], b"{\"result\":[]}".to_vec()),
            (
                302,
                vec![("Location", "http://private.invalid/secret")],
                vec![],
            ),
        ]);
        let client = test_client(url, 2);
        assert_eq!(client.search(&parameters()).unwrap()["result"], json!([]));
        let error = client.search(&parameters()).unwrap_err();
        assert_eq!(error.status_code, Some(302));
        assert!(!error.retryable);
        handle.join().unwrap();
        assert_eq!(requests.try_iter().count(), 3);
    }

    #[test]
    fn retry_after_is_bounded_and_invalid_values_use_backoff() {
        let now = SystemTime::UNIX_EPOCH + Duration::from_secs(1_800_000_000);
        assert_eq!(
            retry_delay(0, Some("0"), now),
            Some(Duration::from_millis(200))
        );
        assert_eq!(retry_delay(0, Some("2"), now), Some(Duration::from_secs(2)));
        assert_eq!(retry_delay(0, Some("3600"), now), None);
        let future = httpdate::fmt_http_date(now + Duration::from_secs(3600));
        assert_eq!(retry_delay(0, Some(&future), now), None);
        let soon = httpdate::fmt_http_date(now + Duration::from_secs(3));
        assert_eq!(
            retry_delay(0, Some(&soon), now),
            Some(Duration::from_secs(3))
        );
        for invalid in ["garbage", "NaN", "inf"] {
            assert_eq!(
                retry_delay(1, Some(invalid), now),
                Some(Duration::from_secs(1))
            );
        }
    }

    #[test]
    fn long_retry_after_returns_control_without_early_retry() {
        let (url, requests, handle) = server(vec![(429, vec![("Retry-After", "3600")], vec![])]);
        let error = test_client(url, 2).search(&parameters()).unwrap_err();
        assert_eq!(error.status_code, Some(429));
        assert!(error.retryable);
        handle.join().unwrap();
        assert_eq!(requests.try_iter().count(), 1);
    }

    #[test]
    fn declared_response_size_limit_is_enforced() {
        let (url, _, handle) = server(vec![(
            200,
            vec![],
            b"{\"result\":[],\"padding\":\"0123456789\"}".to_vec(),
        )]);
        let mut client = test_client(url, 0);
        client.response_limit = 16;
        assert_eq!(
            client.search(&parameters()).unwrap_err().code,
            "RESPONSE_TOO_LARGE"
        );
        handle.join().unwrap();
    }

    #[test]
    fn decoded_gzip_size_is_limited_even_when_wire_body_is_small() {
        // gzip of {"result":[],"padding":"A repeated 256 times"}: 49 bytes on
        // the wire, 282 after decoding. No compression dependency is needed.
        let gzip = vec![
            31, 139, 8, 0, 0, 0, 0, 0, 2, 3, 171, 86, 42, 74, 45, 46, 205, 41, 81, 178, 138, 142,
            213, 81, 42, 72, 76, 73, 201, 204, 75, 87, 178, 82, 114, 28, 225, 64, 169, 22, 0, 248,
            95, 176, 221, 26, 1, 0, 0,
        ];
        let (url, _, handle) = server(vec![(200, vec![("Content-Encoding", "gzip")], gzip)]);
        let mut client = test_client(url, 0);
        client.response_limit = 64;
        assert_eq!(
            client.search(&parameters()).unwrap_err().code,
            "RESPONSE_TOO_LARGE"
        );
        handle.join().unwrap();
    }

    #[test]
    fn malformed_gzip_is_an_invalid_response_without_base64_or_raw_diagnostics() {
        let (url, _, handle) = server(vec![(
            200,
            vec![("Content-Encoding", "gzip")],
            b"private invalid gzip".to_vec(),
        )]);
        let error = test_client(url, 0).search(&parameters()).unwrap_err();
        assert_eq!(error.code, "INVALID_RESPONSE");
        assert!(!error.message.contains("private"));
        assert!(!error.retryable);
        handle.join().unwrap();
    }

    #[test]
    fn response_body_timeout_is_classified_without_error_details() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/exp", listener.local_addr().unwrap());
        let handle = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            socket
                .set_read_timeout(Some(Duration::from_secs(2)))
                .unwrap();
            let mut request = Vec::new();
            let mut buffer = [0; 1024];
            while !request.windows(4).any(|bytes| bytes == b"\r\n\r\n") {
                let count = socket.read(&mut buffer).unwrap();
                assert!(count > 0);
                request.extend_from_slice(&buffer[..count]);
            }
            socket
                .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 40\r\nConnection: close\r\n\r\n{")
                .unwrap();
            socket.flush().unwrap();
            thread::sleep(Duration::from_millis(200));
        });
        let client = Client::with_environment(
            ClientConfig {
                base_url: url,
                timeout: 0.05,
                retries: 0,
            },
            &Environment::default(),
        )
        .unwrap();
        let error = client.search(&parameters()).unwrap_err();
        assert_eq!(error.code, "TIMEOUT");
        assert!(error.retryable);
        handle.join().unwrap();
    }

    #[test]
    fn retry_count_caps_attempts_and_keeps_last_http_status() {
        let (url, requests, handle) = server(vec![
            (502, vec![("Retry-After", "0")], vec![]),
            (503, vec![("Retry-After", "0")], vec![]),
            (504, vec![("Retry-After", "0")], vec![]),
        ]);
        let error = test_client(url, 2).search(&parameters()).unwrap_err();
        assert_eq!(error.status_code, Some(504));
        assert!(error.retryable);
        handle.join().unwrap();
        assert_eq!(requests.try_iter().count(), 3);
    }

    #[test]
    fn proxy_configuration_is_used_and_no_proxy_is_respected() {
        let (proxy, requests, handle) = server(vec![(200, vec![], b"{\"result\":[]}".to_vec())]);
        let environment = Environment {
            http_proxy: Some(proxy.trim_end_matches("/exp").into()),
            ..Environment::default()
        };
        let client = Client::with_environment(
            ClientConfig {
                base_url: "http://unused-api.invalid/exp".into(),
                retries: 0,
                ..ClientConfig::default()
            },
            &environment,
        )
        .unwrap();
        assert!(client.search(&parameters()).is_ok());
        assert!(requests.recv().unwrap().contains("/v1/public/subsidies"));
        handle.join().unwrap();

        let (url, _, handle) = server(vec![(200, vec![], b"{\"result\":[]}".to_vec())]);
        let environment = Environment {
            all_proxy: Some("http://127.0.0.1:9".into()),
            no_proxy: Some("127.0.0.1".into()),
            ..Environment::default()
        };
        let client = Client::with_environment(
            ClientConfig {
                base_url: url,
                retries: 0,
                ..ClientConfig::default()
            },
            &environment,
        )
        .unwrap();
        assert!(client.search(&parameters()).is_ok());
        handle.join().unwrap();
    }

    #[test]
    fn configuration_failures_are_redacted() {
        for base in [
            "file:///private",
            "https://private:secret@example.com/exp",
            "https://example.com/?secret=x",
            "https://example.com/#private",
        ] {
            let error = Client::with_environment(
                ClientConfig {
                    base_url: base.into(),
                    ..ClientConfig::default()
                },
                &Environment::default(),
            )
            .unwrap_err();
            assert_eq!(error.exit_code, 2);
            assert!(!error.message.contains("private"));
            assert!(!error.message.contains("secret"));
        }
        let mut invalid_timeouts = vec![0.0, -1.0, 1e-300, f64::INFINITY, f64::NAN, f64::MAX];
        // Instant's range is platform-dependent: 1e19 seconds overflows on
        // Linux but is representable on Windows. Test overflow only where it
        // actually occurs, without imposing an additional public timeout cap.
        if Instant::now()
            .checked_add(Duration::from_secs_f64(1e19))
            .is_none()
        {
            invalid_timeouts.push(1e19);
        }
        for timeout in invalid_timeouts {
            assert_eq!(
                Client::with_environment(
                    ClientConfig {
                        timeout,
                        ..ClientConfig::default()
                    },
                    &Environment::default()
                )
                .unwrap_err()
                .exit_code,
                2
            );
        }
        let environment = Environment {
            https_proxy: Some("ftp://private:secret@private.invalid".into()),
            ..Environment::default()
        };
        let error = Client::with_environment(ClientConfig::default(), &environment).unwrap_err();
        assert_eq!(error.exit_code, 2);
        assert!(!error.message.contains("private"));
        let directory = tempfile::tempdir().unwrap();
        let environment = Environment {
            cert_file: Some(directory.path().join("private.pem")),
            ..Environment::default()
        };
        assert_eq!(
            validate_tls_environment(&environment)
                .unwrap_err()
                .exit_code,
            2
        );
        fs::write(directory.path().join("private.pem"), b"not a certificate").unwrap();
        assert_eq!(
            validate_tls_environment(&environment)
                .unwrap_err()
                .exit_code,
            2
        );
        let environment = Environment {
            cert_dirs: Some(directory.path().join("missing").into_os_string()),
            ..Environment::default()
        };
        assert_eq!(
            validate_tls_environment(&environment)
                .unwrap_err()
                .exit_code,
            2
        );
    }
}
