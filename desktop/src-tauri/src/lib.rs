//! ZenAgent desktop shell: the app crate around `zenagent-desktop-core`.

pub fn run() {
    zenagent_desktop_core::run(tauri::generate_context!())
}
