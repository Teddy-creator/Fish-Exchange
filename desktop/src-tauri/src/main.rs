#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::{
    net::{SocketAddr, TcpStream},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::Mutex,
    time::Duration,
};

use tauri::{AppHandle, LogicalSize, Manager, Size, State};

#[derive(Default)]
struct ServerState {
    child: Mutex<Option<Child>>,
}

fn server_script_path() -> Result<PathBuf, String> {
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let script = manifest_dir.join("../../scripts/fish_exchange.py");
    script
        .canonicalize()
        .map_err(|error| format!("Failed to resolve Fish Exchange script: {error}"))
}

fn server_ready() -> bool {
    let address: SocketAddr = "127.0.0.1:8765"
        .parse()
        .expect("hardcoded localhost address must parse");
    TcpStream::connect_timeout(&address, Duration::from_millis(150)).is_ok()
}

#[tauri::command]
fn ensure_server(state: State<'_, ServerState>) -> Result<bool, String> {
    if server_ready() {
        return Ok(false);
    }

    let mut guard = state
        .child
        .lock()
        .map_err(|_| "Failed to lock Fish Exchange server state".to_string())?;

    let should_spawn = match guard.as_mut() {
        Some(child) => child
            .try_wait()
            .map_err(|error| format!("Failed to inspect existing Fish Exchange process: {error}"))?
            .is_some(),
        None => true,
    };

    let spawned = if should_spawn {
        let script = server_script_path()?;
        let child = Command::new("python3")
            .arg(script)
            .arg("serve")
            .arg("--host")
            .arg("127.0.0.1")
            .arg("--port")
            .arg("8765")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|error| format!("Failed to launch Fish Exchange server: {error}"))?;
        *guard = Some(child);
        true
    } else {
        false
    };

    drop(guard);

    for _ in 0..48 {
        if server_ready() {
            return Ok(spawned);
        }
        std::thread::sleep(Duration::from_millis(250));
    }

    Err("Fish Exchange server did not become ready in time.".to_string())
}

#[tauri::command]
fn set_window_mode(
    app: AppHandle,
    expanded: bool,
    compact_height: Option<f64>,
    expanded_height: Option<f64>,
) -> Result<(), String> {
    let window = app
        .get_webview_window("main")
        .ok_or_else(|| "Fish Exchange main window not found".to_string())?;
    let available_height = window
        .current_monitor()
        .map_err(|error| format!("Failed to query Fish Exchange monitor: {error}"))?
        .or_else(|| window.primary_monitor().ok().flatten())
        .map(|monitor| monitor.work_area().size.height as f64 / monitor.scale_factor())
        .unwrap_or(980.0);
    let max_compact = (available_height - 44.0).clamp(396.0, 560.0);
    let max_expanded = (available_height - 32.0).max(620.0);
    let measured_compact = compact_height.unwrap_or(444.0).clamp(396.0, max_compact);
    let measured_expanded = expanded_height.unwrap_or(704.0).clamp(620.0, max_expanded);
    let height = if expanded {
        measured_expanded
    } else {
        measured_compact
    };
    window
        .set_size(Size::Logical(LogicalSize::new(440.0, height)))
        .map_err(|error| format!("Failed to resize Fish Exchange window: {error}"))?;
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .manage(ServerState::default())
        .invoke_handler(tauri::generate_handler![ensure_server, set_window_mode])
        .run(tauri::generate_context!())
        .expect("failed to run Fish Exchange desktop");
}
