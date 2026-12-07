mod client;
mod error;
mod files;
mod json;
mod service;

use std::io::{self, Write};
use std::path::PathBuf;

use clap::{Args, Parser, Subcommand, ValueEnum};
use serde_json::{json, Value};

use client::{Client, ClientConfig, SearchParams};
use error::{AppError, Result};

const API_ROOT: &str = "https://api.jgrants-portal.go.jp/exp";

#[derive(Debug, Parser)]
#[command(name = "jgrants", version = concat!(env!("CARGO_PKG_VERSION"), " (Rust)"), about = "CLI for Agents: Jグランツ公開APIを直接利用。MCPサーバー不要。")]
struct Cli {
    #[arg(long, global = true, help = "JSONで出力（既定）。エラーはstderr")]
    json: bool,
    #[arg(
        long,
        global = true,
        env = "JGRANTS_API_BASE_URL",
        hide_env_values = true,
        help = "APIルート。既定は公式 /exp"
    )]
    base_url: Option<String>,
    #[arg(
        long,
        global = true,
        default_value_t = 30.0,
        help = "1回の通信全体のタイムアウト秒（接続から本文の読取完了まで）"
    )]
    timeout: f64,
    #[arg(
        long,
        global = true,
        default_value_t = 2,
        help = "一時的な失敗への追加試行数 0〜5"
    )]
    retries: u8,
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    #[command(about = "補助金を検索。既定はAPI手続の期間内。新規応募の受付は別途確認")]
    Search(SearchArgs),
    #[command(about = "詳細v2と募集回を取得。添付Base64は出力しない")]
    Detail(DetailArgs),
    #[command(about = "公募要領等を保存し、保存先・サイズ・SHA-256を返す")]
    Files(FilesArgs),
    #[command(about = "保存資料を読む。UTF-8は内蔵、PDF/Officeは任意のPython変換機能")]
    Read(ReadArgs),
    #[command(about = "文書変換環境を通信せず診断。JSONのreadyとrecoveryを確認")]
    Doctor(DoctorArgs),
}

#[derive(Debug, Args)]
#[command(
    after_help = "例: jgrants search --keyword 設備 --area 東京都 --limit 20\n検索条件の正式名称: https://github.com/dj-thank/jgrants-cli/blob/main/skills/jgrants/references/api-filters.md"
)]
struct SearchArgs {
    #[arg(long, help = "検索語、2〜255文字")]
    keyword: String,
    #[arg(long, help = "例: 東京都、全国、海外")]
    area: Option<String>,
    #[arg(long, help = "業種の正式名称")]
    industry: Option<String>,
    #[arg(long, help = "利用目的の正式名称")]
    purpose: Option<String>,
    #[arg(long, help = "例: 20名以下")]
    employees: Option<String>,
    #[arg(long, help = "制度名")]
    institution: Option<String>,
    #[arg(long, default_value_t = 1, value_parser = clap::value_parser!(u8).range(0..=1), help = "1:API手続の期間で絞り込む、0:期間で絞り込まない。新規応募受付の保証ではない")]
    acceptance: u8,
    #[arg(long, default_value = "acceptance_end_datetime", value_parser = ["created_date", "acceptance_start_datetime", "acceptance_end_datetime"])]
    sort: String,
    #[arg(long, default_value = "ASC", value_parser = ["ASC", "DESC"], ignore_case = true)]
    order: String,
    #[arg(long, help = "出力する最大件数。API通信量は減らさない")]
    limit: Option<usize>,
}

#[derive(Debug, Args)]
struct DetailArgs {
    #[arg(help = "search結果のid")]
    subsidy_id: String,
    #[arg(long, default_value_t = 2, value_parser = clap::value_parser!(u8).range(1..=2), help = "詳細APIの版。自動切替なし")]
    api_version: u8,
}

#[derive(Debug, Args)]
struct FilesArgs {
    #[arg(help = "search結果のid")]
    subsidy_id: String,
    #[arg(long, default_value_t = 2, value_parser = clap::value_parser!(u8).range(1..=2))]
    api_version: u8,
    #[arg(
        long,
        default_value = "jgrants-files",
        help = "配下に補助金IDのフォルダーを作る"
    )]
    output: PathBuf,
    #[arg(long, help = "既存ファイルの置換を明示的に許可")]
    overwrite: bool,
    #[arg(long, help = "同じAPI応答の詳細も返す（添付Base64を除去）。MCP互換用")]
    include_detail: bool,
}

#[derive(Debug, Args)]
#[command(
    after_help = "変換環境の診断: jgrants doctor --format pdf --json\n追加変換環境の導入: https://github.com/dj-thank/jgrants-cli/blob/main/skills/jgrants/references/setup.md"
)]
struct ReadArgs {
    path: PathBuf,
    #[arg(long, help = "JSONで包まず本文だけを出力する")]
    text: bool,
}

#[derive(Clone, Copy, Debug, ValueEnum)]
enum DoctorFormat {
    All,
    Pdf,
    Office,
    Text,
}

impl DoctorFormat {
    fn as_str(self) -> &'static str {
        match self {
            Self::All => "all",
            Self::Pdf => "pdf",
            Self::Office => "office",
            Self::Text => "text",
        }
    }
}

#[derive(Debug, Args)]
#[command(
    after_help = "診断完了は終了コード0。依存不足はJSONのready:falseとrecoveryで判定。自動導入やAPI通信は行いません。"
)]
struct DoctorArgs {
    #[arg(long, value_enum, default_value_t = DoctorFormat::All, help = "確認する資料形式。textはPythonを起動しない")]
    format: DoctorFormat,
}

fn run(cli: Cli) -> Result<(Value, bool)> {
    if let Command::Doctor(args) = cli.command {
        return Ok((files::doctor(args.format.as_str())?, false));
    }
    if let Command::Read(args) = cli.command {
        if args.text && cli.json {
            return Err(AppError::invalid("--textと--jsonは同時に指定できません。"));
        }
        let mut result = files::read_document(&args.path)?;
        result["schema_version"] = json!(service::SCHEMA_VERSION);
        return Ok((result, args.text));
    }
    let client = Client::new(ClientConfig {
        base_url: cli.base_url.unwrap_or_else(|| API_ROOT.into()),
        timeout: cli.timeout,
        retries: cli.retries,
    })?;
    let result = match cli.command {
        Command::Search(args) => service::search_result(
            &client,
            SearchParams {
                keyword: args.keyword,
                acceptance: args.acceptance,
                sort: args.sort,
                order: args.order,
                target_area_search: args.area,
                industry: args.industry,
                use_purpose: args.purpose,
                target_number_of_employees: args.employees,
                institution_name: args.institution,
            },
            args.limit,
        )?,
        Command::Detail(args) => {
            service::detail_result(&client, &args.subsidy_id, args.api_version)?
        }
        Command::Files(args) => service::files_result(
            &client,
            &args.subsidy_id,
            &args.output,
            args.api_version,
            args.overwrite,
            args.include_detail,
        )?,
        Command::Read(_) | Command::Doctor(_) => unreachable!(),
    };
    Ok((result, false))
}

fn fail(error: AppError) -> i32 {
    let mut stderr = io::stderr().lock();
    let envelope = json!({"schema_version":service::SCHEMA_VERSION, "error":error});
    let _ = serde_json::to_writer(&mut stderr, &envelope);
    let _ = writeln!(stderr);
    error.exit_code
}

fn output_error() -> AppError {
    AppError::new("OUTPUT_ERROR", "標準出力へ書き込めませんでした。", 4)
}

fn write_output(value: &Value, text: bool) -> io::Result<()> {
    let mut stdout = io::stdout().lock();
    if text {
        stdout.write_all(
            value
                .get("content")
                .and_then(Value::as_str)
                .unwrap_or("")
                .as_bytes(),
        )?;
    } else {
        // Preserve the underlying I/O kind, especially a downstream consumer
        // closing its pipe. Error::other would turn BrokenPipe into Other.
        serde_json::to_writer_pretty(&mut stdout, value).map_err(io::Error::from)?;
    }
    writeln!(stdout)
}

fn main() {
    let cli = match Cli::try_parse() {
        Ok(cli) => cli,
        Err(error) => {
            use clap::error::ErrorKind;
            let exit_code = if matches!(
                error.kind(),
                ErrorKind::DisplayHelp | ErrorKind::DisplayVersion
            ) {
                match error.print() {
                    Ok(()) => 0,
                    Err(error) if error.kind() == io::ErrorKind::BrokenPipe => 0,
                    Err(_) => fail(output_error()),
                }
            } else {
                fail(AppError::invalid(error.to_string()))
            };
            std::process::exit(exit_code);
        }
    };
    if ctrlc::set_handler(|| {
        if files::request_interrupt() {
            // The converter loop kills/reaps its child before returning 130.
            return;
        }
        let _ = io::stderr().write_all(b"{\"schema_version\":\"1.0\",\"error\":{\"code\":\"INTERRUPTED\",\"message\":\"Interrupted.\",\"retryable\":false}}\n");
        std::process::exit(130);
    }).is_err() {
        std::process::exit(fail(AppError::new("INTERNAL_ERROR", "中断処理を初期化できません。", 3)));
    }
    let exit_code = match run(cli) {
        Ok((value, text)) => match write_output(&value, text) {
            Ok(()) => 0,
            Err(error) if error.kind() == io::ErrorKind::BrokenPipe => 0,
            Err(_) => fail(output_error()),
        },
        Err(error) => fail(error),
    };
    std::process::exit(exit_code);
}
