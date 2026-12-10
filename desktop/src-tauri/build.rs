fn main() {
    // The bundle icon is compiled into the binary — that is the icon the Dock
    // draws in dev, where there is no .app to read it from. `tauri_build` only
    // asks cargo to re-run for `tauri.conf.json` and `capabilities/`, so a
    // swapped icon changed nothing cargo could see and `cargo run` kept handing
    // back the previous build: the Dock showed the old mark until some
    // unrelated Rust edit forced a rebuild.
    println!("cargo:rerun-if-changed=icons");
    tauri_build::build()
}
