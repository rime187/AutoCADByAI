use crate::mcp::{handle_jsonrpc_text, SERVER_NAME, SERVER_VERSION};
use crate::tools::AppState;
use anyhow::Result;
use axum::extract::{DefaultBodyLimit, State};
use axum::http::{header, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::json;
use std::net::SocketAddr;
use tokio::net::TcpListener;

pub const MAX_HTTP_BODY_BYTES: usize = 4 * 1024 * 1024;

pub fn build_router(state: AppState) -> Router {
    Router::new()
        .route("/health", get(|| async { (StatusCode::OK, Json(json!({ "status": "ok", "service": SERVER_NAME, "version": SERVER_VERSION }))) }))
        .route("/mcp", post(mcp_post_handler).get(|| async { (StatusCode::METHOD_NOT_ALLOWED, [(header::ALLOW, "POST")], "Method Not Allowed: use POST /mcp") }))
        .layer(DefaultBodyLimit::max(MAX_HTTP_BODY_BYTES))
        .with_state(state)
}

async fn mcp_post_handler(State(state): State<AppState>, body: String) -> Response {
    match handle_jsonrpc_text(&state, &body).await {
        Some(resp) => (StatusCode::OK, Json(resp)).into_response(),
        None => StatusCode::ACCEPTED.into_response(),
    }
}

pub async fn serve_http(state: AppState, bind_addr: &str) -> Result<()> {
    let addr: SocketAddr = bind_addr.parse()?;
    let listener = TcpListener::bind(addr).await?;
    tracing::info!("HTTP MCP server listening on http://{addr}");
    axum::serve(listener, build_router(state)).await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::AppConfig;
    use crate::spec::{test_fixtures, SpecManager};
    use serde_json::Value;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpStream;

    async fn send_http(addr: SocketAddr, method: &str, path: &str, body: Option<&str>) -> (u16, String) {
        let mut req = format!("{method} {path} HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\n");
        if let Some(b) = body { req.push_str(&format!("Content-Type: application/json\r\nContent-Length: {}\r\n\r\n{b}", b.len())); } else { req.push_str("\r\n"); }
        let mut s = TcpStream::connect(addr).await.unwrap();
        s.write_all(req.as_bytes()).await.unwrap();
        s.flush().await.unwrap();
        let mut buf = Vec::new();
        s.read_to_end(&mut buf).await.unwrap();
        let text = String::from_utf8_lossy(&buf).into_owned();
        let (head, resp) = text.split_once("\r\n\r\n").unwrap_or((&text, ""));
        let code = head.lines().next().and_then(|l| l.split_whitespace().nth(1)).and_then(|c| c.parse().ok()).unwrap_or(0);
        (code, resp.to_string())
    }

    #[tokio::test]
    async fn http_mcp_routes_health_post_notification_and_get_405() {
        let tmp = std::env::temp_dir().join(format!("sw_cad_http_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&tmp).unwrap();
        let cfg = AppConfig::default();
        let mgr = SpecManager::with_schema_value(tmp.clone(), cfg.clone(), &test_fixtures::embedded_schema()).unwrap();
        let state = AppState::with_spec_manager(tmp.clone(), cfg, mgr);

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move { let _ = axum::serve(listener, build_router(state)).await; });

        let (c, b) = send_http(addr, "GET", "/health", None).await;
        assert_eq!(c, 200);
        let h: Value = serde_json::from_str(&b).unwrap();
        assert!(h["status"] == "ok" && h["service"] == "sworks-mcp");
        assert_eq!(send_http(addr, "GET", "/mcp", None).await.0, 405);

        let (c, b) = send_http(addr, "POST", "/mcp", Some(r#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#)).await;
        assert!(c == 202 && b.is_empty());

        let (c, b) = send_http(addr, "POST", "/mcp", Some(r#"{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}"#)).await;
        assert!(c == 200 && serde_json::from_str::<Value>(&b).unwrap()["result"]["serverInfo"]["name"] == "sworks-mcp");

        let (c, b) = send_http(addr, "POST", "/mcp", Some(r#"{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"cad_run_script","arguments":{"kind":"part","script":"print(1)"}}}"#)).await;
        let gr: Value = serde_json::from_str(&b).unwrap();
        let p: Value = serde_json::from_str(gr["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
        assert!(c == 200 && gr["result"]["isError"] == true && p["code"] == "SPEC_GATE_BLOCKED");

        server.abort();
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
