use serde::{Deserialize, Serialize};
use std::{
    fs,
    net::{SocketAddr, TcpStream},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex},
    thread,
    time::Duration,
};
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, TrayIconBuilder, TrayIconEvent},
    Manager, RunEvent, WindowEvent,
};

#[derive(Default)]
struct DaemonState(Arc<Mutex<Option<Child>>>);

#[derive(Serialize, Deserialize)]
struct DaemonConnection { host: String, port: u16, token: String }

fn sau_home() -> PathBuf {
    if let Ok(custom) = std::env::var("SAU_DESKTOP_HOME") { return PathBuf::from(custom); }
    let home = std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    home.join(".sau-desktop")
}

fn read_daemon_info() -> Result<DaemonConnection, String> {
    let dir = sau_home();
    let info_raw = fs::read_to_string(dir.join("daemon.json")).map_err(|e| format!("无法读取 daemon.json: {e}"))?;
    let info: serde_json::Value = serde_json::from_str(&info_raw).map_err(|e| format!("daemon.json 解析失败: {e}"))?;
    let port = info["port"].as_u64().unwrap_or(0) as u16;
    if port == 0 { return Err("daemon.json 端口无效".into()); }
    let token = fs::read_to_string(dir.join("daemon.token")).map_err(|e| format!("无法读取 daemon.token: {e}"))?.trim().to_string();
    if token.is_empty() { return Err("daemon.token 为空".into()); }
    Ok(DaemonConnection { host: info["host"].as_str().unwrap_or("127.0.0.1").to_string(), port, token })
}

fn is_port_reachable(host: &str, port: u16) -> bool {
    let Ok(addr) = format!("{host}:{port}").parse::<SocketAddr>() else { return false; };
    TcpStream::connect_timeout(&addr, Duration::from_millis(150)).is_ok()
}

fn resolve_embedded_python(app: &tauri::AppHandle) -> Option<(PathBuf, PathBuf)> {
    let res_dir = app.path().resource_dir().ok()?;
    for root in [res_dir.join("resources").join("embedded-python"), res_dir.join("embedded-python")] {
        let exe = if cfg!(target_os = "windows") { root.join("python.exe") } else { root.join("bin").join("python3") };
        if exe.is_file() { return Some((root, exe)); }
    }
    None
}

#[tauri::command]
async fn get_daemon_connection(state: tauri::State<'_, DaemonState>) -> Result<DaemonConnection, String> {
    let child_arc = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        for _ in 0..80 {
            if let Ok(mut guard) = child_arc.lock() {
                if let Some(child) = guard.as_mut() {
                    if let Ok(Some(status)) = child.try_wait() {
                        return Err(format!("本地 Python 控制面已退出（状态: {status}）"));
                    }
                }
            }
            if let Ok(conn) = read_daemon_info() {
                if is_port_reachable(&conn.host, conn.port) { return Ok(conn); }
            }
            thread::sleep(Duration::from_millis(100));
        }
        Err("等待本地 Python 控制面启动超时".into())
    }).await.map_err(|e| format!("读取控制面连接失败: {e}"))?
}

#[tauri::command]
fn keychain_set(account: String, secret: String) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    {
        let status = Command::new("/usr/bin/security")
            .args(["add-generic-password", "-U", "-s", "com.makergain.saudesktop", "-a", &account, "-w", &secret])
            .status().map_err(|e| e.to_string())?;
        return if status.success() { Ok(()) } else { Err("Keychain 写入失败".into()) };
    }
    #[cfg(not(target_os = "macos"))]
    { let _ = (account, secret); Ok(()) }
}

#[tauri::command]
fn keychain_get(account: String) -> Result<String, String> {
    #[cfg(target_os = "macos")]
    {
        let out = Command::new("/usr/bin/security")
            .args(["find-generic-password", "-s", "com.makergain.saudesktop", "-a", &account, "-w"])
            .output().map_err(|e| e.to_string())?;
        return if out.status.success() { Ok(String::from_utf8_lossy(&out.stdout).trim().to_string()) } else { Err("Keychain 未找到该条目".into()) };
    }
    #[cfg(not(target_os = "macos"))]
    { let _ = account; Err("当前平台暂未启用系统 Keychain 桥接".into()) }
}

#[tauri::command]
fn keychain_delete(account: String) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    { let _ = Command::new("/usr/bin/security").args(["delete-generic-password", "-s", "com.makergain.saudesktop", "-a", &account]).status(); }
    let _ = account;
    Ok(())
}

fn spawn_python_daemon(app: &tauri::AppHandle) -> Option<Child> {
    if let Ok(conn) = read_daemon_info() {
        if is_port_reachable(&conn.host, conn.port) { return None; }
    }
    let _ = fs::remove_file(sau_home().join("daemon.json"));
    let mut cmd = if let Some((root, exe)) = resolve_embedded_python(app) {
        let mut c = Command::new(exe);
        c.args(["-m", "sau_desktop.daemon", "--port", "0"]).current_dir(root)
            .env("PYTHONNOUSERSITE", "1").env("PYTHONDONTWRITEBYTECODE", "1");
        c
    } else {
        let mut c = Command::new("uv");
        c.args(["run", "--directory", "../backend", "sau-daemon", "--port", "0"]);
        c
    };
    cmd.stdin(Stdio::null());
    #[cfg(target_os = "windows")]
    { use std::os::windows::process::CommandExt; cmd.creation_flags(0x0800_0000); }
    cmd.spawn().ok()
}

pub fn run() {
    let app = tauri::Builder::default()
        .manage(DaemonState::default())
        .invoke_handler(tauri::generate_handler![get_daemon_connection, keychain_set, keychain_get, keychain_delete])
        .setup(|app| {
            let handle = app.handle().clone();
            if let Some(child) = spawn_python_daemon(&handle) { *app.state::<DaemonState>().0.lock().unwrap() = Some(child); }
            let show = MenuItem::with_id(app, "show", "打开主界面", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "退出 撒豆自动投稿", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &quit])?;
            let mut tray = TrayIconBuilder::new().menu(&menu);
            if let Some(icon) = app.default_window_icon() { tray = tray.icon(icon.clone()); }
            let _tray = tray
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => { if let Some(w) = app.get_webview_window("main") { let _ = w.show(); let _ = w.set_focus(); } }
                    "quit" => app.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click { button: MouseButton::Left, .. } = event {
                        if let Some(w) = tray.app_handle().get_webview_window("main") { let _ = w.show(); let _ = w.set_focus(); }
                    }
                })
                .build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event { api.prevent_close(); let _ = window.hide(); }
        })
        .build(tauri::generate_context!())
        .expect("error building 撒豆自动投稿");

    app.run(|app_handle, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { has_visible_windows: false, .. } => {
            if let Some(w) = app_handle.get_webview_window("main") { let _ = w.show(); let _ = w.set_focus(); }
        }
        RunEvent::Exit => {
            if let Some(mut child) = app_handle.state::<DaemonState>().0.lock().unwrap().take() { let _ = child.kill(); let _ = child.wait(); }
        }
        _ => {}
    });
}
