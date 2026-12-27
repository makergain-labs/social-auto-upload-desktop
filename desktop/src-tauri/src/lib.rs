use serde::{Deserialize, Serialize};
use std::{fs::{self, OpenOptions}, io::Write, net::{SocketAddr, TcpStream}, path::PathBuf, process::{Child, Command, Stdio}, sync::{atomic::{AtomicBool, Ordering}, Arc, Mutex}, thread, time::Duration};
use tauri::{menu::{Menu, MenuItem}, tray::{MouseButton, TrayIconBuilder, TrayIconEvent}, Emitter, Manager, RunEvent, WindowEvent};
use tauri_plugin_autostart::{MacosLauncher, ManagerExt};
static CLOSE_ASKED: AtomicBool = AtomicBool::new(false);
#[derive(Default)] struct DaemonState(Arc<Mutex<Option<Child>>>);
#[derive(Serialize, Deserialize)] struct DaemonConnection { host: String, port: u16, token: String }
fn platform_home_dir() -> PathBuf {
    #[cfg(target_os = "windows")] if let Some(p) = std::env::var_os("USERPROFILE").filter(|v| !v.is_empty()) { return PathBuf::from(p); }
    #[cfg(target_os = "windows")] if let (Some(d), Some(p)) = (std::env::var_os("HOMEDRIVE"), std::env::var_os("HOMEPATH")) {
        let s = format!("{}{}", d.to_string_lossy(), p.to_string_lossy()); if !s.trim().is_empty() { return PathBuf::from(s); }
    }
    std::env::var_os("HOME").filter(|v| !v.is_empty()).map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."))
}
fn sadou_home() -> PathBuf {
    for key in ["SADOU_HOME", "SAU_DESKTOP_HOME"] {
        if let Ok(raw) = std::env::var(key) { let t = raw.trim();
            if t == "~" { return platform_home_dir(); }
            if let Some(r) = t.strip_prefix("~/").or_else(|| t.strip_prefix("~\\")) { return platform_home_dir().join(r); }
            if !t.is_empty() { return PathBuf::from(t); }
        }
    }
    let (p, old) = (platform_home_dir().join(".sadou"), platform_home_dir().join(".sau-desktop")); if !p.exists() && old.exists() { old } else { p }
}
fn request_graceful_daemon_shutdown(child: &mut Child) {
    if let Ok(c) = read_daemon_info() { if let Ok(a) = format!("{}:{}", c.host, c.port).parse::<SocketAddr>() {
            if let Ok(mut s) = TcpStream::connect_timeout(&a, Duration::from_millis(500)) {
                let _ = s.set_write_timeout(Some(Duration::from_millis(500))); let req = format!("POST /api/v1/daemon/shutdown HTTP/1.1\r\nHost: {}:{}\r\nAuthorization: Bearer {}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", c.host, c.port, c.token);
                let _ = s.write_all(req.as_bytes()).and_then(|_| s.flush());
            }
    }}
    for _ in 0..50 { match child.try_wait() { Ok(Some(_)) => return, Ok(None) => thread::sleep(Duration::from_millis(50)), Err(_) => break } }
    let _ = child.kill(); let _ = child.wait();
}
fn utc_date_ts() -> (String, String) {
    let now = time::OffsetDateTime::now_utc(); let (h, m, s) = now.to_hms();
    (now.date().to_string(), format!("{}T{h:02}:{m:02}:{s:02}Z", now.date()))
}
fn bootstrap_log_path() -> PathBuf { sadou_home().join("logs").join(format!("daemon-bootstrap-{}.log", utc_date_ts().0)) }
fn open_bootstrap_log() -> Option<fs::File> {
    let p = bootstrap_log_path();
    if let Some(dir) = p.parent() { let _ = fs::create_dir_all(dir); #[cfg(unix)] { use std::os::unix::fs::PermissionsExt; let _ = fs::set_permissions(dir, fs::Permissions::from_mode(0o700)); } }
    let f = OpenOptions::new().create(true).append(true).open(&p).ok()?;
    #[cfg(unix)] { use std::os::unix::fs::PermissionsExt; let _ = fs::set_permissions(&p, fs::Permissions::from_mode(0o600)); }
    Some(f)
}
fn bootstrap_log_tail(max_lines: usize) -> String {
    let Ok(raw) = fs::read_to_string(bootstrap_log_path()) else { return String::new(); };
    let mut lines: Vec<&str> = raw.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
    if lines.len() > max_lines { lines = lines.split_off(lines.len() - max_lines); } lines.join("\n")
}
fn read_daemon_info() -> Result<DaemonConnection, String> {
    let dir = sadou_home(); let info_raw = fs::read_to_string(dir.join("daemon.json")).map_err(|e| format!("无法读取 daemon.json: {e}"))?;
    let info: serde_json::Value = serde_json::from_str(&info_raw).map_err(|e| format!("daemon.json 解析失败: {e}"))?;
    let port = info["port"].as_u64().unwrap_or(0) as u16; if port == 0 { return Err("daemon.json 端口无效".into()); }
    let token = fs::read_to_string(dir.join("daemon.token")).map_err(|e| format!("无法读取 daemon.token: {e}"))?.trim().to_string();
    if token.is_empty() { return Err("daemon.token 为空".into()); }
    Ok(DaemonConnection { host: info["host"].as_str().unwrap_or("127.0.0.1").to_string(), port, token })
}
fn is_port_reachable(host: &str, port: u16) -> bool {
    format!("{host}:{port}").parse::<SocketAddr>().is_ok_and(|addr| TcpStream::connect_timeout(&addr, Duration::from_millis(150)).is_ok())
}
fn resolve_embedded_python(app: &tauri::AppHandle) -> Option<(PathBuf, PathBuf)> {
    let res_dir = app.path().resource_dir().ok()?;
    [res_dir.join("resources").join("embedded-python"), res_dir.join("embedded-python")].into_iter()
        .map(|root| { let exe = root.join(if cfg!(target_os = "windows") { "python.exe" } else { "bin/python3" }); (root, exe) }).find(|(_, exe)| exe.is_file())
}

#[tauri::command] async fn get_daemon_connection(state: tauri::State<'_, DaemonState>) -> Result<DaemonConnection, String> {
    let child_arc = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        for _ in 0..80 {
        if let Ok(mut g) = child_arc.lock() { if let Some(ch) = g.as_mut() { if let Ok(Some(st)) = ch.try_wait() {
            let tail = bootstrap_log_tail(8);
            return Err(if tail.is_empty() { format!("本地 Python 控制面已退出（状态: {st}）") } else { format!("本地 Python 控制面已退出（状态: {st}）\n最近日志：\n{tail}") });
        }}}
        if let Ok(conn) = read_daemon_info() { if is_port_reachable(&conn.host, conn.port) { return Ok(conn); } }
            thread::sleep(Duration::from_millis(100));
        }
        Err("等待本地 Python 控制面启动超时".into())
    }).await.map_err(|e| format!("读取控制面连接失败: {e}"))?
}
#[tauri::command] fn keychain_supported() -> bool { cfg!(any(target_os = "macos", target_os = "windows")) }
#[tauri::command] fn keychain_set(account: String, secret: String) -> Result<(), String> {
    #[cfg(any(target_os = "macos", target_os = "windows"))]
    { let e = keyring::Entry::new("com.makergain.sadou", &account).map_err(|e| format!("系统凭据库初始化失败: {e}"))?; return e.set_password(&secret).map_err(|e| format!("系统凭据库写入失败: {e}")); }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    { let _ = (account, secret); Err("当前操作系统暂未启用系统凭据库安全存储，请暂勿在此保存外部 API 密钥".into()) }
}
#[tauri::command] fn keychain_get(account: String) -> Result<String, String> {
    #[cfg(any(target_os = "macos", target_os = "windows"))]
    { for svc in ["com.makergain.sadou", "com.makergain.saudesktop"] { if let Ok(p) = keyring::Entry::new(svc, &account).and_then(|e| e.get_password()) { return Ok(p); } } return Err("系统凭据库未找到该条目".into()); }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    { let _ = account; Err("当前平台暂未启用系统凭据库桥接".into()) }
}
#[tauri::command] fn keychain_delete(account: String) -> Result<(), String> {
    #[cfg(any(target_os = "macos", target_os = "windows"))]
    for svc in ["com.makergain.sadou", "com.makergain.saudesktop"] { if let Ok(e) = keyring::Entry::new(svc, &account) { if let Err(err) = e.delete_credential() { if !matches!(err, keyring::Error::NoEntry) { return Err(format!("系统凭据库删除失败: {err}")); } } } }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))] { let _ = account; } Ok(())
}
#[tauri::command] fn quit_app(app: tauri::AppHandle) { app.exit(0); }
fn show_main(app: &tauri::AppHandle) { if let Some(w) = app.get_webview_window("main") { let _ = w.unminimize(); let _ = w.show(); let _ = w.set_focus(); } }
/// Written once the user has been told that closing the window keeps the app running.
fn close_hint_path() -> PathBuf { sadou_home().join("close-hint-seen") }
#[tauri::command] fn keep_in_background(app: tauri::AppHandle) { let _ = fs::write(close_hint_path(), "1"); if let Some(w) = app.get_webview_window("main") { let _ = w.hide(); } }
#[tauri::command] fn autostart_enabled(app: tauri::AppHandle) -> Result<bool, String> { app.autolaunch().is_enabled().map_err(|e| e.to_string()) }
#[tauri::command] fn set_autostart(app: tauri::AppHandle, enabled: bool) -> Result<(), String> {
    let a = app.autolaunch(); if enabled { a.enable() } else if a.is_enabled().unwrap_or(false) { a.disable() } else { Ok(()) }.map_err(|e| e.to_string())
}
#[tauri::command] fn open_external_url(url: String) -> Result<(), String> {
    let t = url.trim();
    let rest = t.strip_prefix("https://").or_else(|| t.strip_prefix("http://"));
    if !rest.is_some_and(|r| !r.is_empty()) || t.chars().any(|c| matches!(c, '\r' | '\n' | '\0')) { return Err("仅支持打开 http/https 链接".into()); }
    #[cfg(target_os = "macos")] let mut cmd = { let mut c = Command::new("open"); c.arg(t); c };
    #[cfg(target_os = "windows")] let mut cmd = { use std::os::windows::process::CommandExt; let mut c = Command::new("rundll32"); c.args(["url.dll,FileProtocolHandler", t]).creation_flags(0x0800_0000); c };
    #[cfg(all(unix, not(target_os = "macos")))] let mut cmd = { let mut c = Command::new("xdg-open"); c.arg(t); c };
    cmd.spawn().map_err(|e| format!("无法打开浏览器: {e}"))?; Ok(())
}
fn spawn_python_daemon(app: &tauri::AppHandle) -> Option<Child> {
    if let Ok(conn) = read_daemon_info() { if is_port_reachable(&conn.host, conn.port) { return None; } }
    let _ = fs::remove_file(sadou_home().join("daemon.json"));
    let py = if cfg!(target_os = "windows") { "backend/.venv/Scripts/python.exe" } else { "backend/.venv/bin/python3" };
    let args = ["-m", "sadou.daemon", "--port", "0"];
    let mut cmd = if let Some((root, exe)) = resolve_embedded_python(app) {
        let mut c = Command::new(exe); c.args(args).current_dir(root).env("PYTHONNOUSERSITE", "1").env("PYTHONDONTWRITEBYTECODE", "1"); c
    } else if let Some(py) = [PathBuf::from("..").join(py), PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..").join(py)].into_iter().find(|p| p.is_file()) {
        let mut c = Command::new(py); c.args(args).env("PYTHONNOUSERSITE", "1"); c
    } else { let mut c = Command::new("uv"); c.args(["run", "--directory", "../backend", "sadou-daemon", "--port", "0"]); c };
    cmd.stdin(Stdio::null()); let mut log_file = open_bootstrap_log();
    if let Some(ref mut f) = log_file {
        let args: Vec<_> = cmd.get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        let _ = writeln!(f, "\n=== [{}] spawn: {} {} ===", utc_date_ts().1, cmd.get_program().to_string_lossy(), args.join(" "));
        if let Ok(out) = f.try_clone() { cmd.stdout(Stdio::from(out)); }
        if let Ok(err) = f.try_clone() { cmd.stderr(Stdio::from(err)); }
    }
    #[cfg(target_os = "windows")] { use std::os::windows::process::CommandExt; cmd.creation_flags(0x0800_0000); }
    match cmd.spawn() {
        Ok(child) => Some(child),
        Err(err) => { if let Some(ref mut f) = log_file { let _ = writeln!(f, "[{}] ERROR spawn failed: {err}", utc_date_ts().1); } None }
    }
}

#[tauri::command] fn set_brand_mood(app: tauri::AppHandle, mood: &str) -> Result<(), String> {
    let tray = app.tray_by_id("main").ok_or("Missing tray")?;
    let icon = match mood {
        "publishing" => Some(tauri::include_image!("./icons/tray-publishing.png")),
        "harvest" => Some(tauri::include_image!("./icons/tray-harvest.png")),
        "idle" => None, _ => return Err("Unknown icon".into()),
    };
    #[cfg(target_os = "macos")] {
        use objc2::{AllocAnyThread, MainThreadMarker};
        use objc2_app_kit::{NSApplication, NSImage};
        let png: Option<&[u8]> = match mood { "publishing" => Some(include_bytes!("../icons/publishing.png")), "harvest" => Some(include_bytes!("../icons/harvest.png")), _ => None };
        app.run_on_main_thread(move || {
            let image = png.and_then(|bytes| NSImage::initWithData(NSImage::alloc(), &objc2_foundation::NSData::with_bytes(bytes)));
            // AppKit runs on the main thread. Passing nil restores the bundle icon.
            unsafe { NSApplication::sharedApplication(MainThreadMarker::new().unwrap()).setApplicationIconImage(image.as_deref()) }
        }).map_err(|e| e.to_string())?;
        if icon.is_none() { return tray.set_icon_templated(Some(tauri::include_image!("./icons/tray-icon-macos.png"))).map_err(|e| e.to_string()); }
    }
    #[cfg(not(target_os = "macos"))] if let (Some(w), Some(img)) = (app.get_webview_window("main"), icon.clone().or_else(|| app.default_window_icon().cloned())) { let _ = w.set_icon(img); }
    tray.set_icon(icon.or_else(|| Some(tauri::include_image!("./icons/tray-icon.png")))).map_err(|e| e.to_string())
}

pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| show_main(app))) // must stay the first plugin
        .plugin(tauri_plugin_autostart::init(MacosLauncher::LaunchAgent, Some(vec!["--hidden"])))
        .manage(DaemonState::default())
        .invoke_handler(tauri::generate_handler![get_daemon_connection, keychain_supported, keychain_set, keychain_get, keychain_delete, quit_app, keep_in_background, autostart_enabled, set_autostart, open_external_url, set_brand_mood])
        .setup(|app| {
            let handle = app.handle().clone();
        if let Some(child) = spawn_python_daemon(&handle) { *app.state::<DaemonState>().0.lock().unwrap() = Some(child); }
        let menu = Menu::with_items(app, &[&MenuItem::with_id(app, "show", "打开主界面", true, None::<&str>)?, &MenuItem::with_id(app, "quit", "退出 撒豆自动投稿", true, None::<&str>)?])?;
        #[cfg(target_os = "macos")] let tray = TrayIconBuilder::with_id("main").menu(&menu).icon_templated(tauri::include_image!("./icons/tray-icon-macos.png"));
        #[cfg(not(target_os = "macos"))] let tray = TrayIconBuilder::with_id("main").menu(&menu).icon(tauri::include_image!("./icons/tray-icon.png"));
        let _tray = tray
            .on_menu_event(|app, e| match e.id.as_ref() { "show" => show_main(app), "quit" => app.exit(0), _ => {} })
            .on_tray_icon_event(|t, e| if let TrayIconEvent::Click { button: MouseButton::Left, .. } = e { show_main(t.app_handle()) })
            .build(app)?;
        if !std::env::args().any(|a| a == "--hidden") { show_main(&handle); } Ok(())
        })
        .on_window_event(|w, e| if let WindowEvent::CloseRequested { api, .. } = e {
            api.prevent_close();
            // Ask once. A second click always hides, so a stuck page can never trap the window.
            if close_hint_path().exists() || CLOSE_ASKED.swap(true, Ordering::Relaxed) || w.emit("close-asked", ()).is_err() { let _ = w.hide(); }
        })
        .build(tauri::generate_context!())
        .expect("error building 撒豆自动投稿");
    app.run(|h, e| match e {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { has_visible_windows: false, .. } => show_main(h),
        RunEvent::Exit => if let Some(mut c) = h.state::<DaemonState>().0.lock().unwrap().take() { request_graceful_daemon_shutdown(&mut c); },
        _ => {}
    });
}
