//! The `REIMS_VGPU_WINDOW_*` variables, read once per process. An unset or unparsable value is
//! the default.
//!
//! - `REIMS_VGPU_WINDOW_BORDERLESS`: `1`, `true`, `yes` or `on`, in any case, makes each
//!   window a borderless one that fills its screen. Default: titled windows.
//! - `REIMS_VGPU_WINDOW_SCREENS`: a comma-separated list of host screen indices (spaces
//!   allowed): display i opens on the screen the list's i-th entry names. One bad entry unsets
//!   the whole list. Default: display i on screen i (`screens::pick_screen`).
//! - `REIMS_VGPU_WINDOW_REFRESH_RATE`: a refresh rate in hertz, above 0 and at most 1000, such
//!   as `60` or `59.94`: each window's display offers every size at that one rate alone, at most
//!   its screen's (reims-vgpu-graphics' `Screen::fixed_rate`), titled or borderless. Default: the
//!   screen's rates.
//! - `REIMS_VGPU_WINDOW_IMPL`: on macOS, `sdl`, in any case, opens SDL3's window (`sdl`) in
//!   place of AppKit's, in a build with the `macos-sdl` feature, on by default (one without it
//!   logs that, and opens AppKit's). Default: AppKit's. Linux has SDL3's alone, and reads no
//!   value.
//! - `REIMS_VGPU_WINDOW_HOST_DROP_URL`: `http://127.0.0.1:<port>/<path>` and nothing else (the
//!   literal loopback address, a port in 1..=65535): files dropped on a guest window are posted
//!   there (`crate::host_drop`). Any other value leaves host-drop off, logged once without the
//!   value. Default: off.
//! - `REIMS_VGPU_WINDOW_HOST_DROP_TOKEN`: the bearer token such a post carries; empty is none.
//!   Default: none.
//! - Reims-Go's `REIMS_GO_DROP_URL` and `REIMS_GO_DROP_TOKEN` are fallback host-drop values
//!   only when the canonical endpoint is unset. An authenticated `/v1/host-drop` bridge also
//!   accepts text. A canonical endpoint keeps its own token and remains file-only.
//! - `REIMS_VGPU_WINDOW_CAPTURE=0` leaves input ungrabbed (default: on), and
//!   `REIMS_VGPU_WINDOW_FIXED_MODE=1` keeps the configured guest display mode (default: off).
//! - `REIMS_VGPU_WINDOW_RELEASE_KEYS`, or `REIMS_PLUGIN_LOCAL_CAPTURE_SHORTCUT_KEYS` when
//!   unset, adds a release shortcut. `REIMS_PLUGIN_LOCAL_CAPTURE_SHORTCUT_RELEASE_ON_LEAVE`
//!   releases input on mouse leave. The built-in release chord remains available.

use std::sync::OnceLock;

/// The borderless switch's variable.
pub const BORDERLESS_VAR: &str = "REIMS_VGPU_WINDOW_BORDERLESS";
/// The screen list's variable.
pub const SCREENS_VAR: &str = "REIMS_VGPU_WINDOW_SCREENS";
/// The window implementation's variable (macOS).
pub const IMPL_VAR: &str = "REIMS_VGPU_WINDOW_IMPL";
/// The set refresh rate's variable.
pub const REFRESH_RATE_VAR: &str = "REIMS_VGPU_WINDOW_REFRESH_RATE";
/// The highest refresh rate the variable takes, in hertz.
pub const REFRESH_RATE_MAX_HZ: f64 = 1000.0;
/// The host-drop endpoint's variable.
pub const HOST_DROP_URL_VAR: &str = "REIMS_VGPU_WINDOW_HOST_DROP_URL";
/// The host-drop post's bearer token's variable.
pub const HOST_DROP_TOKEN_VAR: &str = "REIMS_VGPU_WINDOW_HOST_DROP_TOKEN";
/// The launcher's capture switch.
pub const CAPTURE_VAR: &str = "REIMS_VGPU_WINDOW_CAPTURE";
/// The launcher's fixed guest display mode switch.
pub const FIXED_MODE_VAR: &str = "REIMS_VGPU_WINDOW_FIXED_MODE";
/// An additional release shortcut.
pub const RELEASE_KEYS_VAR: &str = "REIMS_VGPU_WINDOW_RELEASE_KEYS";
const PLUGIN_RELEASE_KEYS_VAR: &str = "REIMS_PLUGIN_LOCAL_CAPTURE_SHORTCUT_KEYS";
const PLUGIN_RELEASE_ON_LEAVE_VAR: &str = "REIMS_PLUGIN_LOCAL_CAPTURE_SHORTCUT_RELEASE_ON_LEAVE";
/// Capture stays enabled when no launcher preference is set.
pub const CAPTURE_DEFAULT: bool = true;
/// What the variables say.
#[derive(Clone, Debug, PartialEq)]
pub struct Settings {
    /// Borderless windows that fill their screens.
    pub borderless: bool,
    /// The host screen of each display, by port; empty when unset.
    pub screens: Vec<usize>,
    /// Which window a display opens on macOS.
    pub window_impl: WindowImpl,
    /// The one refresh rate each display offers, in thousandths of a hertz; `None` when unset.
    pub refresh_mhz: Option<u32>,
    /// Whether the launcher permits keyboard grabs and pointer locks.
    pub capture: bool,
    /// Keep offering the configured guest mode instead of the window's pixels.
    pub fixed_mode: bool,
    /// An additional release shortcut supplied by the launcher.
    pub release_keys: Option<String>,
    /// Release captured input when the mouse leaves the window.
    pub release_on_leave: bool,
    /// The selected bridge accepts text drops as well as files.
    pub host_drop_text: bool,
    /// Where files dropped on a guest window are posted, the loopback URL of
    /// `REIMS_VGPU_WINDOW_HOST_DROP_URL`; `None` (host-drop off) when unset, empty, or not that
    /// URL.
    pub host_drop_url: Option<String>,
    /// The bearer token such a post carries (`REIMS_VGPU_WINDOW_HOST_DROP_TOKEN`); `None` when
    /// unset or empty. Its `Debug` writes nothing ([`HostDropToken`]).
    pub host_drop_token: Option<HostDropToken>,
}

/// A host-drop post's bearer token ([`HOST_DROP_TOKEN_VAR`]). Its `Debug` writes nothing, so no
/// `{:?}` of the settings ever shows the token.
#[derive(Clone, PartialEq, Eq)]
pub struct HostDropToken(String);

impl HostDropToken {
    /// The token, as the post's `Authorization` header carries it.
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl std::fmt::Debug for HostDropToken {
    /// Nothing: the token is never written by a `{:?}`.
    fn fmt(&self, _: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        Ok(())
    }
}

impl Default for Settings {
    fn default() -> Settings {
        Settings {
            borderless: false,
            screens: Vec::new(),
            window_impl: WindowImpl::AppKit,
            refresh_mhz: None,
            capture: CAPTURE_DEFAULT,
            fixed_mode: false,
            release_keys: None,
            release_on_leave: false,
            host_drop_text: false,
            host_drop_url: None,
            host_drop_token: None,
        }
    }
}

/// Which window a display opens on macOS (`REIMS_VGPU_WINDOW_IMPL`). Linux has SDL3's alone.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum WindowImpl {
    /// AppKit's window, view and events (`shell`, `view`).
    #[default]
    AppKit,
    /// SDL3's window, over Cocoa, with the macOS extensions (`sdl`).
    Sdl,
}

/// The window implementation a value names: SDL3's for `sdl`, in any case and spaces aside, else
/// AppKit's.
pub fn parse_impl(value: Option<&str>) -> WindowImpl {
    match value {
        Some(value) if value.trim().eq_ignore_ascii_case("sdl") => WindowImpl::Sdl,
        _ => WindowImpl::AppKit,
    }
}

/// The settings the variables' values give, each `None` where unset.
pub fn parse(borderless: Option<&str>, screens: Option<&str>) -> Settings {
    Settings {
        borderless: borderless.is_some_and(parse_switch),
        screens: screens.and_then(parse_screens).unwrap_or_default(),
        ..Settings::default()
    }
}

/// A refresh rate in hertz, spaces aside, in thousandths of a hertz: `None` for one that is not
/// a number above 0 and at most [`REFRESH_RATE_MAX_HZ`].
pub fn parse_refresh_rate(value: Option<&str>) -> Option<u32> {
    let hz = value?.trim().parse::<f64>().ok()?;
    if !(hz.is_finite() && hz > 0.0 && hz <= REFRESH_RATE_MAX_HZ) {
        return None;
    }
    #[expect(
        clippy::as_conversions,
        reason = "a rate above 0 and at most 1000 Hz, rounded to nearest: at most 1 000 000"
    )]
    let mhz = (hz * 1000.0).round() as u32;
    (mhz > 0).then_some(mhz)
}

/// The host-drop endpoint a value names, spaces aside: the value itself where it is the
/// loopback URL of [`HOST_DROP_URL_VAR`] ([`crate::host_drop::parse_host_drop_url`]), else
/// `None` — unset, empty, or any other value, which [`settings`] logs once without it.
fn host_drop_url(value: Option<&str>) -> Option<String> {
    let value = value?.trim();
    if value.is_empty() {
        return None;
    }
    crate::host_drop::parse_host_drop_url(value).map(|_| value.to_owned())
}

/// The bearer token a value gives, spaces aside: `None` where unset or empty, and where it
/// holds whitespace or a control (no such token can ride in a header).
fn host_drop_token(value: Option<&str>) -> Option<HostDropToken> {
    let token = value?.trim();
    if token.is_empty() || token.chars().any(|c| c.is_whitespace() || c.is_control()) {
        None
    } else {
        Some(HostDropToken(token.to_owned()))
    }
}

/// Whether a switch's value turns it on.
fn parse_switch(value: &str) -> bool {
    let value = value.trim();
    ["1", "true", "yes", "on"]
        .iter()
        .any(|on| value.eq_ignore_ascii_case(on))
}

/// A list of screen indices, or `None` if any entry is not one.
fn parse_screens(value: &str) -> Option<Vec<usize>> {
    value
        .split(',')
        .map(|entry| entry.trim().parse::<usize>().ok())
        .collect()
}

/// A canonical endpoint is authoritative, even when explicitly empty or invalid. Keep its
/// token in the same namespace so an alias can never send a token to another endpoint.
fn select_drop_values<'a>(url: Option<&'a str>, token: Option<&'a str>, compat_url: Option<&'a str>, compat_token: Option<&'a str>) -> (Option<&'a str>, Option<&'a str>, bool) {
    if url.is_some() { (url, token, false) } else { (compat_url, compat_token, true) }
}

fn text_drop_bridge(compat: bool, url: Option<&str>, token: Option<&HostDropToken>) -> bool {
    compat && token.is_some() && url.and_then(crate::host_drop::parse_host_drop_url)
        .is_some_and(|url| url.path == "/v1/host-drop")
}

/// Capture defaults on; only an explicit false value disables it.
pub fn parse_capture(value: Option<&str>) -> bool {
    value.is_none_or(|value| !["0", "false", "no", "off"].iter().any(|off| value.trim().eq_ignore_ascii_case(off)))
}

/// Fixed guest mode defaults off.
pub fn parse_fixed_mode(value: Option<&str>) -> bool {
    value.is_some_and(parse_switch)
}

/// The process's settings, read from its environment the first time they are asked for. A
/// value that is not UTF-8 counts as unset.
pub fn settings() -> &'static Settings {
    static SETTINGS: OnceLock<Settings> = OnceLock::new();
    SETTINGS.get_or_init(|| {
        let var = |name: &str| std::env::var(name).ok();
        let (borderless, screens) = (var(BORDERLESS_VAR), var(SCREENS_VAR));
        let canonical_url = var(HOST_DROP_URL_VAR);
        let canonical_token = var(HOST_DROP_TOKEN_VAR);
        let compat_url = var("REIMS_GO_DROP_URL");
        let compat_token = var("REIMS_GO_DROP_TOKEN");
        let (drop_url, drop_token, compat) = select_drop_values(
            canonical_url.as_deref(), canonical_token.as_deref(),
            compat_url.as_deref(), compat_token.as_deref(),
        );
        let host_drop_url = host_drop_url(drop_url);
        let token = host_drop_token(drop_token);
        let host_drop_text = text_drop_bridge(compat, host_drop_url.as_deref(), token.as_ref());
        // Read once, here: an unusable endpoint is logged once, and neither value is logged.
        if drop_url.is_some_and(|v| !v.trim().is_empty()) && host_drop_url.is_none() {
            log::warn!(
                target: "reims_vgpu_window",
                "the host-drop endpoint is not http://127.0.0.1:<port>/<path>: host-drop stays off"
            );
        }
        Settings {
            window_impl: parse_impl(var(IMPL_VAR).as_deref()),
            refresh_mhz: parse_refresh_rate(var(REFRESH_RATE_VAR).as_deref()),
            capture: parse_capture(var(CAPTURE_VAR).as_deref()),
            fixed_mode: parse_fixed_mode(var(FIXED_MODE_VAR).as_deref()),
            release_keys: var(RELEASE_KEYS_VAR).or_else(|| var(PLUGIN_RELEASE_KEYS_VAR)),
            release_on_leave: var(PLUGIN_RELEASE_ON_LEAVE_VAR).as_deref().is_some_and(parse_switch),
            host_drop_token: token,
            host_drop_text,
            host_drop_url,
            ..parse(borderless.as_deref(), screens.as_deref())
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Unset or unparsable values are the defaults
    #[test]
    fn unset_or_unparsable_values_are_the_defaults() {
        assert_eq!(parse(None, None), Settings::default());
        assert_eq!(parse(Some("maybe"), Some("one,two")), Settings::default());
        assert_eq!(parse(Some(""), Some("")), Settings::default());
    }

    /// Borderless is on for 1, true, yes and on, in any case
    #[test]
    fn borderless_takes_the_usual_words() {
        for on in ["1", "true", "TRUE", "Yes", "on", "ON", " on "] {
            assert!(parse(Some(on), None).borderless, "{on:?}");
        }
        for off in ["0", "false", "no", "off", "2", "enabled", "y"] {
            assert!(!parse(Some(off), None).borderless, "{off:?}");
        }
    }

    /// The screen list is comma-separated indices, spaces allowed; one bad entry unsets it
    #[test]
    fn the_screen_list_is_all_or_nothing() {
        assert_eq!(parse(None, Some("1,0")).screens, vec![1, 0]);
        assert_eq!(parse(None, Some(" 2 , 0,1 ")).screens, vec![2, 0, 1]);
        assert_eq!(parse(None, Some("3")).screens, vec![3]);
        for bad in ["1,,0", "1,0,", "1;0", "-1,0", "1,x", "1.5", ","] {
            assert_eq!(
                parse(None, Some(bad)).screens,
                Vec::<usize>::new(),
                "{bad:?}"
            );
        }
    }

    /// The refresh rate is a number of hertz above 0 and at most 1000, decimals and spaces
    /// allowed; anything else is unset
    #[test]
    fn the_refresh_rate_is_a_positive_number_of_hertz() {
        assert_eq!(parse_refresh_rate(Some("60")), Some(60_000));
        assert_eq!(parse_refresh_rate(Some(" 120 ")), Some(120_000));
        assert_eq!(parse_refresh_rate(Some("59.94")), Some(59_940));
        assert_eq!(parse_refresh_rate(Some("1000")), Some(1_000_000));
        assert_eq!(parse_refresh_rate(None), None);
        for bad in [
            "", "0", "-60", "0.0001", "1000.5", "nan", "inf", "60Hz", "sixty", "6O",
        ] {
            assert_eq!(parse_refresh_rate(Some(bad)), None, "{bad:?}");
        }
    }

    /// The window is AppKit's unless the variable names SDL3's
    #[test]
    fn the_window_is_appkits_unless_sdl_is_named() {
        for sdl in ["sdl", "SDL", " Sdl "] {
            assert_eq!(parse_impl(Some(sdl)), WindowImpl::Sdl, "{sdl:?}");
        }
        for other in ["", "appkit", "sdl3", "1", "cocoa"] {
            assert_eq!(parse_impl(Some(other)), WindowImpl::AppKit, "{other:?}");
        }
        assert_eq!(parse_impl(None), WindowImpl::AppKit);
    }

    /// The host-drop endpoint is the literal loopback URL, spaces aside; unset or empty is off
    #[test]
    fn the_host_drop_url_is_the_loopback_url_or_off() {
        assert_eq!(host_drop_url(None), None);
        assert_eq!(host_drop_url(Some("")), None);
        assert_eq!(host_drop_url(Some("  ")), None);
        assert_eq!(
            host_drop_url(Some(" http://127.0.0.1:7311/host-drop ")),
            Some("http://127.0.0.1:7311/host-drop".to_owned())
        );
        assert_eq!(
            host_drop_url(Some("https://127.0.0.1:7311/host-drop")),
            None
        );
        assert_eq!(host_drop_url(Some("http://localhost:7311/host-drop")), None);
    }

    /// The bearer token is the trimmed value; unset, empty, or holding whitespace is none
    #[test]
    fn the_host_drop_token_is_the_trimmed_value_or_none() {
        assert_eq!(host_drop_token(None), None);
        assert_eq!(host_drop_token(Some("")), None);
        assert_eq!(host_drop_token(Some("  ")), None);
        assert_eq!(
            host_drop_token(Some(" sekrit ")),
            Some(HostDropToken("sekrit".to_owned()))
        );
        assert_eq!(host_drop_token(Some("sek rit")), None);
        assert_eq!(host_drop_token(Some("sek\trit")), None);
    }

    /// Every variable the window reads is named for the window: `REIMS_VGPU_WINDOW_*`
    #[test]
    fn every_variable_is_named_for_the_window() {
        for name in [
            BORDERLESS_VAR,
            SCREENS_VAR,
            IMPL_VAR,
            REFRESH_RATE_VAR,
            HOST_DROP_URL_VAR,
            HOST_DROP_TOKEN_VAR,
        ] {
            assert!(name.starts_with("REIMS_VGPU_WINDOW_"), "{name}");
        }
        assert_eq!(HOST_DROP_URL_VAR, "REIMS_VGPU_WINDOW_HOST_DROP_URL");
        assert_eq!(HOST_DROP_TOKEN_VAR, "REIMS_VGPU_WINDOW_HOST_DROP_TOKEN");
    }

    /// The token never shows in a `{:?}` of the settings, nor of itself
    #[test]
    fn the_token_never_shows_in_debug() {
        let settings = Settings {
            host_drop_url: Some("http://127.0.0.1:7311/host-drop".to_owned()),
            host_drop_token: host_drop_token(Some("sekrit")),
            ..Settings::default()
        };
        assert_eq!(
            settings.host_drop_token.as_ref().map(HostDropToken::as_str),
            Some("sekrit")
        );
        let printed = format!("{settings:?} {:?}", settings.host_drop_token);
        assert!(!printed.contains("sekrit"), "{printed}");
        assert!(printed.contains("host_drop_token"), "{printed}");
    }

    #[test]
    fn drop_aliases_preserve_explicit_choices_and_keep_matching_tokens() {
        assert_eq!(select_drop_values(None, Some("unused"), Some("compat"), Some("ct")), (Some("compat"), Some("ct"), true));
        assert_eq!(select_drop_values(Some(""), None, Some("compat"), Some("ct")), (Some(""), None, false));
        assert_eq!(select_drop_values(Some("bad"), Some("token"), Some("compat"), Some("ct")), (Some("bad"), Some("token"), false));
    }

    #[test]
    fn only_the_authenticated_reims_go_endpoint_accepts_text_drops() {
        let token = host_drop_token(Some("test-token"));
        assert!(text_drop_bridge(true, Some("http://127.0.0.1:19847/v1/host-drop"), token.as_ref()));
        assert!(!text_drop_bridge(false, Some("http://127.0.0.1:19847/v1/host-drop"), token.as_ref()));
        assert!(!text_drop_bridge(true, Some("http://127.0.0.1:19847/v1/host-drop"), None));
        assert!(!text_drop_bridge(true, Some("http://127.0.0.1:19847/other/v1/host-drop"), token.as_ref()));
        assert!(!text_drop_bridge(true, Some("http://localhost:19847/v1/host-drop"), token.as_ref()));
    }

    #[test]
    fn capture_and_fixed_mode_keep_defaults_and_explicit_choices() {
        assert!(parse_capture(None));
        assert!(!parse_fixed_mode(None));
        for value in ["0", "false", "NO", " off "] {
            assert!(!parse_capture(Some(value)));
            assert!(!parse_fixed_mode(Some(value)));
        }
        for value in ["1", "true", "YES", " on "] {
            assert!(parse_capture(Some(value)));
            assert!(parse_fixed_mode(Some(value)));
        }
    }

    /// The settings are read once and kept
    #[test]
    fn the_settings_are_read_once() {
        assert!(std::ptr::eq(settings(), settings()));
    }
}
