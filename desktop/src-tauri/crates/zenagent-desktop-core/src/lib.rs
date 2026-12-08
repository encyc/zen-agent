//! ZenAgent desktop shell library.

mod rpc;

use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Manager, RunEvent, WindowEvent,
};

/// Bring the main window back from the background (tray click, dock reopen).
fn show_main(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// What a downstream app crate configures; everything else is derived from
/// the app crate's own `tauri.conf.json`.
#[derive(Clone, Debug)]
pub struct ShellOptions {
    /// The CLI this shell resolves and spawns (`zen` upstream).
    pub sidecar_name: String,
}

impl Default for ShellOptions {
    fn default() -> Self {
        Self {
            sidecar_name: "zen".to_string(),
        }
    }
}

/// The tray labels the shell installs, derived from the app crate's product
/// name so a downstream build reads its own identity everywhere.
#[derive(Debug, PartialEq)]
struct TrayLabels {
    open: String,
    quit: String,
    tooltip: String,
}

fn tray_labels(name: &str) -> TrayLabels {
    // A missing or blank `productName` falls back to the upstream identity:
    // half-empty tray strings read worse than a wrong-but-complete name.
    let name = if name.trim().is_empty() {
        "ZenAgent"
    } else {
        name.trim()
    };
    TrayLabels {
        open: format!("Open {name}"),
        quit: format!("Quit {name}"),
        tooltip: name.to_string(),
    }
}

pub fn run(context: tauri::Context<tauri::Wry>, options: ShellOptions) {
    // An empty `plugins.updater.pubkey` means this build has no release key:
    // the updater plugin cannot verify anything, so it is never registered and
    // the frontend hides the update UI (see `__UPDATE_ENABLED__` in vite.config).
    let updater_configured = context
        .config()
        .plugins
        .0
        .get("updater")
        .and_then(|updater| updater.get("pubkey"))
        .and_then(|pubkey| pubkey.as_str())
        .is_some_and(|pubkey| !pubkey.trim().is_empty());

    // The tray speaks the app crate's identity: `productName` comes from the
    // invoking crate's own `tauri.conf.json` (upstream ships "ZenAgent", so
    // the labels are byte-identical to the previous hardcoded ones). Computed
    // before the builder because `setup`'s closure must be 'static.
    let name = context.config().product_name.clone().unwrap_or_default();
    let labels = tray_labels(&name);

    let mut builder = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        // A run can finish while the window is hidden in the tray, so the
        // shell owns the OS notification surface; the frontend calls it when a
        // run settles and the app is in the background.
        .plugin(tauri_plugin_notification::init())
        .manage(rpc::RpcState::default())
        .manage(options)
        // Closing the main window goes to the background: the zen runtime (and
        // any background task it is running) stays alive, and the tray (or the
        // macOS dock) brings the window back. Quitting is the tray menu's job —
        // that is the only path that ends the runtime. A detached session
        // window (`session-*`) closes normally: the session keeps running in
        // the resident slot either way.
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "main" {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            rpc::rpc_start,
            rpc::rpc_send,
            rpc::rpc_stop,
            rpc::rpc_alive,
            rpc::runtime_probe,
            rpc::get_initial_state,
            rpc::relaunch_app,
            rpc::open_external,
        ])
        .setup(|app| {
            // Warm the login-shell env cache off the main thread so the first
            // rpc_start does not pay the (up to 3s) harvest cost. The window
            // starts hidden (see tauri.conf.json) and the webview calls show()
            // once its first paint is ready.
            std::thread::spawn(rpc::prewarm_shell_env);
            let open = MenuItem::with_id(app, "open", labels.open, true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", labels.quit, true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open, &quit])?;
            TrayIconBuilder::with_id("main")
                .icon(app.default_window_icon().expect("bundle icon").clone())
                .tooltip(labels.tooltip)
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_tray_icon_event(|tray, event| {
                    // Left click opens the window; the context menu lives on
                    // the right click (Windows/Linux convention).
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main(tray.app_handle());
                    }
                })
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "open" => show_main(app),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .build(app)?;
            Ok(())
        });
    if updater_configured {
        builder = builder.plugin(tauri_plugin_updater::Builder::new().build());
    }

    builder
        .build(context)
        .expect("error while building tauri application")
        .run(|app_handle, event| match event {
            RunEvent::Exit => {
                if let Some(state) = app_handle.try_state::<rpc::RpcState>() {
                    rpc::kill_all(state.inner());
                }
            }
            // macOS: clicking the dock icon re-opens the hidden window.
            #[cfg(target_os = "macos")]
            RunEvent::Reopen { .. } => show_main(app_handle),
            _ => {}
        })
}

#[cfg(test)]
mod identity_tests {
    use super::*;

    #[test]
    fn tray_labels_follow_the_product_name() {
        let labels = tray_labels("灵器 AI");
        assert_eq!(labels.open, "Open 灵器 AI");
        assert_eq!(labels.quit, "Quit 灵器 AI");
        assert_eq!(labels.tooltip, "灵器 AI");
    }

    #[test]
    fn a_blank_product_name_falls_back_to_zenagent() {
        // A downstream `tauri.conf.json` without (or with a blank)
        // `productName` must not render half-empty tray strings.
        let labels = tray_labels("   ");
        assert_eq!(labels.open, "Open ZenAgent");
        assert_eq!(labels.quit, "Quit ZenAgent");
        assert_eq!(labels.tooltip, "ZenAgent");
    }
}
