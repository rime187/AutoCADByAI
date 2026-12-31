mod config;
mod mcp;
mod runner;
mod session;
mod spec;
mod tools;
mod verify;

use anyhow::{anyhow, bail, Result};
use clap::{Args, Parser, Subcommand};
use serde_json::Value;
use std::path::PathBuf;
use tools::{
    AppState, DoctorParams, DrawingParams, ExportParams, FinalizeParams, InspectParams,
    RenderParams, RunScriptParams, SessionParams, SpecInitParams, VerifyParams,
};
use tracing_subscriber::EnvFilter;

#[derive(Parser, Debug)]
#[command(name = "sworks-mcp", version, about = "Spec-First SolidWorks 2021-2026 3D & 2D CAD MCP server (Stdio/HTTP) and CLI")]
struct Cli {
    #[arg(long, value_name = "ADDR")]
    http: Option<String>,
    #[command(subcommand)]
    command: Option<Commands>,
}

#[derive(Args, Debug)]
struct ServeArgs {
    #[arg(long)] stdio: bool,
    #[arg(long, value_name = "ADDR")] http: Option<String>,
}

#[derive(Subcommand, Debug)]
enum Commands {
    Serve(ServeArgs),
    Doctor { #[arg(long)] task_id: Option<String> },
    Session { #[arg(value_parser = ["start", "status", "recycle", "shutdown"])] action: String },
    SpecInit { #[arg(value_name = "PATH")] path: Option<PathBuf>, #[arg(long = "spec", value_name = "PATH")] spec_flag: Option<PathBuf> },
    RunScript { #[arg(long, value_parser = ["part", "assembly", "drawing"])] kind: String, #[arg(long)] script_file: PathBuf, #[arg(long)] task_id: Option<String>, #[arg(long)] timeout_secs: Option<u64> },
    Inspect { file: String, #[arg(long)] include_interferences: bool, #[arg(long)] task_id: Option<String> },
    Verify { #[arg(long)] task_id: Option<String> },
    Render { file: String, #[arg(long, num_args = 1.., value_delimiter = ',')] views: Option<Vec<String>>, #[arg(long)] task_id: Option<String> },
    Export { file: String, #[arg(long, num_args = 1.., value_delimiter = ',')] formats: Option<Vec<String>>, #[arg(long)] no_verify_step: bool, #[arg(long)] task_id: Option<String> },
    /// Generate GB/ISO/ANSI 2D engineering drawings (.SLDDRW, PDF, 1:1 DXF/DWG, PNG) from 3D models
    Drawing {
        /// Path/filename to .SLDPRT, .SLDASM, .STEP, .STP, or 'all' for an active Spec task
        file: String,
        #[arg(long)]
        task_id: Option<String>,
        #[arg(long)]
        out_dir: Option<String>,
        #[arg(long)]
        pack: bool,
        #[arg(long, value_parser = ["gb", "iso", "ansi"])]
        standard: Option<String>,
        #[arg(long, value_parser = ["first_angle", "third_angle"])]
        projection: Option<String>,
        #[arg(long)]
        sheet_size: Option<String>,
        #[arg(long)]
        scale: Option<String>,
        #[arg(long)]
        template: Option<String>,
        #[arg(long, num_args = 1.., value_delimiter = ',')]
        views: Option<Vec<String>>,
        #[arg(long, num_args = 1.., value_delimiter = ',')]
        formats: Option<Vec<String>>,
        #[arg(long)]
        no_dxf_scale_1to1: bool,
        #[arg(long = "note", num_args = 1..)]
        notes: Option<Vec<String>>,
    },
    Finalize { #[arg(long)] task_id: Option<String>, #[arg(long)] shutdown: bool },
}

#[tokio::main]
async fn main() -> Result<()> {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    let _ = tracing_subscriber::fmt().with_env_filter(filter).with_writer(std::io::stderr).with_ansi(false).try_init();

    let cli = Cli::parse();
    let repo_root = config::discover_repo_root()?;
    let cfg = config::load_config(&repo_root)?;

    let server_state = |repo_root, cfg| {
        let state = AppState::new(repo_root, cfg, true);
        let sm = state.spec_manager.clone();
        tokio::task::spawn_blocking(move || { let _ = sm.schema_loaded(); });
        state
    };

    if let Some(addr) = cli.http {
        if cli.command.is_some() { bail!("Cannot combine top-level --http with a subcommand; use `serve --http <ADDR>`"); }
        return mcp::http::serve_http(server_state(repo_root, cfg), &addr).await;
    }

    match cli.command {
        None => mcp::stdio::serve_stdio(server_state(repo_root, cfg)).await,
        Some(Commands::Serve(a)) => {
            let state = server_state(repo_root, cfg);
            match a.http {
                Some(addr) if !a.stdio => mcp::http::serve_http(state, &addr).await,
                Some(_) => bail!("Cannot specify both --stdio and --http"),
                None => mcp::stdio::serve_stdio(state).await,
            }
        }
        Some(cmd) => {
            let state = AppState::new(repo_root, cfg, false);
            let outcome = match cmd {
                Commands::Doctor { task_id } => tools::cad_doctor(&state, DoctorParams { task_id }).await,
                Commands::Session { action } => tools::cad_session(&state, SessionParams { action }).await,
                Commands::SpecInit { path, spec_flag } => {
                    let p = path.or(spec_flag).ok_or_else(|| anyhow!("Provide <PATH> or --spec <PATH> to spec.json"))?;
                    tools::cad_spec_init(&state, SpecInitParams { spec: Value::String(p.display().to_string()) }).await
                }
                Commands::RunScript { kind, script_file, task_id, timeout_secs } => {
                    let script = std::fs::read_to_string(&script_file)?;
                    tools::cad_run_script(&state, RunScriptParams { kind, script, task_id, timeout_secs }).await
                }
                Commands::Inspect { file, include_interferences, task_id } => tools::cad_inspect(&state, InspectParams { file, include_interferences, task_id }).await,
                Commands::Verify { task_id } => tools::cad_verify(&state, VerifyParams { task_id }).await,
                Commands::Render { file, views, task_id } => tools::cad_render(&state, RenderParams { file, views, task_id }).await,
                Commands::Export { file, formats, no_verify_step, task_id } => tools::cad_export(&state, ExportParams { file, formats, verify_step: Some(!no_verify_step), task_id }).await,
                Commands::Drawing {
                    file, task_id, out_dir, pack, standard, projection,
                    sheet_size, scale, template, views, formats, no_dxf_scale_1to1, notes,
                } => {
                    tools::cad_drawing(&state, DrawingParams {
                        file, task_id, out_dir, pack, standard, projection,
                        sheet_size, scale, template, views, sections: None, details: None,
                        formats, dxf_scale_1to1: Some(!no_dxf_scale_1to1), title_block: None, notes,
                    }).await
                }
                Commands::Finalize { task_id, shutdown } => tools::cad_finalize(&state, FinalizeParams { task_id, shutdown }).await,
                Commands::Serve(_) => unreachable!(),
            };
            println!("{}", serde_json::to_string_pretty(&outcome.payload).unwrap_or_else(|_| outcome.payload.to_string()));
            std::process::exit(if outcome.is_error { 1 } else { 0 });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cli_parses_comma_and_space_delimited_views_and_formats() {
        let c1 = Cli::try_parse_from(["sworks-mcp", "render", "bracket.SLDPRT", "--views", "iso,front,top,right"]).unwrap();
        assert!(matches!(c1.command, Some(Commands::Render { views: Some(v), .. }) if v == ["iso", "front", "top", "right"]));
        let c2 = Cli::try_parse_from(["sworks-mcp", "render", "bracket.SLDPRT", "--views", "iso", "front", "top", "right"]).unwrap();
        assert!(matches!(c2.command, Some(Commands::Render { views: Some(v), .. }) if v == ["iso", "front", "top", "right"]));
        let c3 = Cli::try_parse_from(["sworks-mcp", "export", "bracket.SLDPRT", "--formats", "step,stl"]).unwrap();
        assert!(matches!(c3.command, Some(Commands::Export { formats: Some(f), .. }) if f == ["step", "stl"]));
        let c4 = Cli::try_parse_from([
            "sworks-mcp", "drawing", "bracket_shaft_asm.SLDASM", "--pack", "--standard", "gb",
            "--sheet-size", "A3", "--formats", "slddrw,pdf,dxf,png", "--views", "front,top,left,iso",
        ]).unwrap();
        assert!(matches!(c4.command, Some(Commands::Drawing { pack: true, formats: Some(f), .. }) if f == ["slddrw", "pdf", "dxf", "png"]));
        let c5 = Cli::try_parse_from(["sworks-mcp", "run-script", "--kind", "drawing", "--script-file", "drw.py"]).unwrap();
        assert!(matches!(c5.command, Some(Commands::RunScript { kind, .. }) if kind == "drawing"));
    }
}
