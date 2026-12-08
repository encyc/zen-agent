//! ZenAgent desktop shell: the app crate around `zenagent-desktop-core`.

use zenagent_desktop_core::ShellOptions;

pub fn run() {
    zenagent_desktop_core::run(tauri::generate_context!(), ShellOptions::default())
}
