use crate::mcp::handle_jsonrpc_text;
use crate::tools::AppState;
use anyhow::Result;
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncWrite, AsyncWriteExt, BufReader};

pub async fn serve_stdio(state: AppState) -> Result<()> {
    serve_stdio_io(state, tokio::io::stdin(), tokio::io::stdout()).await
}

pub async fn serve_stdio_io<R: AsyncRead + Unpin, W: AsyncWrite + Unpin>(state: AppState, reader: R, mut writer: W) -> Result<()> {
    let mut lines = BufReader::new(reader).lines();
    while let Some(line) = lines.next_line().await? {
        let trimmed = line.trim_start_matches('\u{feff}').trim();
        if trimmed.is_empty() { continue; }
        if let Some(resp) = handle_jsonrpc_text(&state, trimmed).await {
            writer.write_all(serde_json::to_string(&resp)?.as_bytes()).await?;
            writer.write_all(b"\n").await?;
            writer.flush().await?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::AppConfig;
    use crate::spec::{test_fixtures, SpecManager};
    use serde_json::Value;

    #[tokio::test]
    async fn stdio_framing_suppresses_notification_output() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_stdio_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let cfg = AppConfig::default();
        let mgr = SpecManager::with_schema_value(tmp.clone(), cfg.clone(), &test_fixtures::embedded_schema()).unwrap();
        let state = AppState::with_spec_manager(tmp.clone(), cfg, mgr);

        let input = concat!(
            r#"{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}"#, "\n",
            r#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#, "\n",
            r#"{"jsonrpc":"2.0","id":2,"method":"tools/list"}"#, "\n"
        );
        let mut output = Vec::new();
        serve_stdio_io(state, input.as_bytes(), &mut output).await.unwrap();
        let lines: Vec<&str> = std::str::from_utf8(&output).unwrap().lines().collect();
        assert_eq!(lines.len(), 2);
        let (r1, r2): (Value, Value) = (serde_json::from_str(lines[0]).unwrap(), serde_json::from_str(lines[1]).unwrap());
        assert!(r1["id"] == 1 && r1["result"]["protocolVersion"] == "2025-03-26" && r2["id"] == 2 && r2["result"]["tools"].as_array().unwrap().len() == 10);
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
