//! Text committed by a host IME or injected as Unicode, forwarded to the client's local bridge.
//!
//! SDL's queue hook does not see messages sent straight to a window. Each participating HWND
//! therefore has a subclass on its owning thread. Physical keys stay with SDL; composing keys
//! stay with the default IME window, and a result read from IMM is not passed to DefWindowProc
//! again (which would generate WM_IME_CHAR). The worker acknowledges HTTP responses and stops
//! forwarding on failure, without retrying an ambiguous delivery or blocking the UI thread.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::ptr::null_mut;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, SyncSender, TrySendError};
use std::sync::{Arc, OnceLock};
use std::time::Duration;

use windows_sys::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
use windows_sys::Win32::UI::Input::Ime::{
    GCS_RESULTSTR, IACE_DEFAULT, ImmAssociateContextEx, ImmGetCompositionStringW, ImmGetContext,
    ImmReleaseContext,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    CallWindowProcW, DefWindowProcW, GWLP_WNDPROC, SetWindowLongPtrW, WM_CHAR, WM_IME_CHAR,
    WM_IME_COMPOSITION, WM_IME_ENDCOMPOSITION, WM_IME_SETCONTEXT, WM_IME_STARTCOMPOSITION,
    WM_KEYDOWN, WM_KEYUP, WM_KILLFOCUS, WM_NCDESTROY, WM_SYSKEYDOWN, WM_SYSKEYUP, WM_UNICHAR,
    WNDPROC,
};

const VK_PROCESSKEY: usize = 0xE5;
const VK_PACKET: usize = 0xE7;
const UNICODE_NOCHAR: usize = 0xFFFF;
const TIMEOUT: Duration = Duration::from_millis(500);
const BURST: Duration = Duration::from_millis(35);
const MAX_COMPOSITION_BYTES: usize = 64 * 1024;

struct Bridge {
    sender: SyncSender<String>,
    healthy: Arc<AtomicBool>,
}

impl Bridge {
    fn enqueue(&self, text: String) -> bool {
        if !self.healthy.load(Ordering::Acquire) {
            return false;
        }
        match self.sender.try_send(text) {
            Ok(()) => true,
            Err(TrySendError::Full(_)) => {
                stop(&self.healthy, "the input queue is full; text was not forwarded");
                false
            }
            Err(TrySendError::Disconnected(_)) => {
                stop(&self.healthy, "the input worker stopped; text was not forwarded");
                false
            }
        }
    }
}

static BRIDGE: OnceLock<Bridge> = OnceLock::new();

/// Whether the configured worker is running. Invalid configuration leaves SDL's normal input.
pub(super) fn enabled() -> bool {
    BRIDGE.get().is_some_and(|b| b.healthy.load(Ordering::Acquire))
}

fn endpoint(raw: &str) -> Option<(SocketAddr, String)> {
    let rest = raw.trim().strip_prefix("http://127.0.0.1:")?;
    let (port, path) = rest.split_once('/').map_or((rest, "/v1/host-text".to_owned()),
        |(port, path)| (port, format!("/{path}")));
    let port: u16 = port.parse().ok()?;
    if port == 0 || path.bytes().any(|b| b <= b' ' || b == 0x7F) {
        return None;
    }
    Some((SocketAddr::from(([127, 0, 0, 1], port)), path))
}

/// Starts once, before SDL makes its windows. Nothing is installed for an absent endpoint/token.
pub(super) fn start() {
    if BRIDGE.get().is_some() {
        return;
    }
    let (Ok(url), Ok(token)) = (
        std::env::var("REIMS_GO_INPUT_URL"),
        std::env::var("REIMS_GO_INPUT_TOKEN"),
    ) else {
        return;
    };
    let Some((addr, path)) = endpoint(&url) else {
        log::warn!(target: "reims_vgpu_window", "host text bridge ignored: invalid loopback endpoint");
        return;
    };
    if token.is_empty() || token.bytes().any(|b| b <= b' ' || b == 0x7F) {
        log::warn!(target: "reims_vgpu_window", "host text bridge ignored: invalid token");
        return;
    }
    let (sender, receiver) = mpsc::sync_channel(512);
    let healthy = Arc::new(AtomicBool::new(true));
    let worker_health = Arc::clone(&healthy);
    match std::thread::Builder::new().name("reims-vgpu.ime".into()).spawn(move || {
        worker(receiver, addr, path, token, &worker_health);
    }) {
        Ok(_) => {
            let _ = BRIDGE.set(Bridge { sender, healthy });
        }
        Err(error) => log::warn!(target: "reims_vgpu_window", "host text bridge did not start: {error}"),
    }
}

fn stop(healthy: &AtomicBool, why: &str) {
    if healthy.swap(false, Ordering::AcqRel) {
        log::warn!(target: "reims_vgpu_window",
            "host text forwarding stopped ({why}); text may not have arrived. Physical keyboard \
             input remains available; restart the VM after restoring the client input bridge");
    }
}

fn worker(receiver: Receiver<String>, addr: SocketAddr, path: String, token: String, healthy: &AtomicBool) {
    while let Ok(mut text) = receiver.recv() {
        if !healthy.load(Ordering::Acquire) {
            return;
        }
        // Strings reach this channel as complete Unicode scalars or whole IMM results. A burst
        // limit therefore never cuts a surrogate pair, as a limit on UTF-16 units could.
        if !text.ends_with('\n') {
            while text.len() < 8192 {
                match receiver.recv_timeout(BURST) {
                    Ok(next) => {
                        text.push_str(&next);
                        if text.ends_with('\n') {
                            break;
                        }
                    }
                    Err(RecvTimeoutError::Timeout | RecvTimeoutError::Disconnected) => break,
                }
            }
        }
        if let Err(error) = post(addr, &path, &token, &text) {
            stop(healthy, &error.to_string());
            return;
        }
    }
    healthy.store(false, Ordering::Release);
}

/// A failed response after writing may already have delivered the text: never retry it.
fn post(addr: SocketAddr, path: &str, token: &str, text: &str) -> io::Result<()> {
    let mut stream = TcpStream::connect_timeout(&addr, TIMEOUT)?;
    stream.set_write_timeout(Some(TIMEOUT))?;
    stream.set_read_timeout(Some(TIMEOUT))?;
    write!(stream,
        "POST {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {token}\r\n\
         Content-Type: text/plain; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        text.len())?;
    stream.write_all(text.as_bytes())?;
    let mut response = String::new();
    // Bound even a malformed local server's status line.
    BufReader::new(stream).take(4096).read_line(&mut response)?;
    let mut fields = response.split_whitespace();
    let version = fields.next();
    let status = fields.next().and_then(|s| s.parse::<u16>().ok());
    match (version, status) {
        (Some("HTTP/1.0" | "HTTP/1.1"), Some(200..=299)) => Ok(()),
        (_, Some(status)) => Err(io::Error::other(format!("the input bridge returned HTTP {status}"))),
        _ => Err(io::Error::other("the input bridge did not acknowledge the text")),
    }
}

#[derive(Default)]
struct Utf16 {
    high: Option<u16>,
    carriage_return: bool,
}

impl Utf16 {
    fn unit(&mut self, unit: u16) -> String {
        if (0xD800..=0xDBFF).contains(&unit) {
            let replaced = self.high.replace(unit).is_some();
            return if replaced { "\u{FFFD}".into() } else { String::new() };
        }
        let units = match self.high.take() {
            Some(high) => vec![high, unit],
            None => vec![unit],
        };
        self.normalized(&String::from_utf16_lossy(&units))
    }

    fn normalized(&mut self, text: &str) -> String {
        let mut output = String::new();
        for ch in text.chars() {
            if ch == '\n' && std::mem::take(&mut self.carriage_return) {
                continue;
            }
            self.carriage_return = ch == '\r';
            if ch >= ' ' || matches!(ch, '\r' | '\n' | '\t') {
                output.push(if ch == '\r' { '\n' } else { ch });
            }
        }
        output
    }
}

#[derive(Debug, PartialEq, Eq)]
enum Action {
    Sdl,
    Consume,
    Default { release: bool },
    Text(String),
    Result,
    Probe,
}

#[derive(Default)]
struct Input {
    composing: bool,
    packet: bool,
    native_scans: HashSet<u16>,
    utf16: Utf16,
}

impl Input {
    fn route(&mut self, message: u32, wparam: usize, lparam: isize) -> Action {
        let scan = ((lparam.cast_unsigned() >> 16) & 0x1FF) as u16;
        match message {
            WM_KEYDOWN | WM_SYSKEYDOWN => {
                self.packet = matches!(wparam, VK_PACKET | VK_PROCESSKEY);
                // Ctrl+Alt+Win must still reach the library's release chord during composition.
                let modifier = matches!(wparam, 0x10..=0x12 | 0x5B | 0x5C | 0xA0..=0xA5);
                if self.packet || (self.composing && !modifier) {
                    self.native_scans.insert(scan);
                    Action::Default { release: self.packet }
                } else {
                    Action::Sdl
                }
            }
            WM_KEYUP | WM_SYSKEYUP => {
                if self.native_scans.remove(&scan) || matches!(wparam, VK_PACKET | VK_PROCESSKEY) {
                    Action::Default { release: false }
                } else {
                    Action::Sdl
                }
            }
            WM_IME_STARTCOMPOSITION => {
                self.composing = true;
                Action::Default { release: true }
            }
            WM_IME_ENDCOMPOSITION => {
                self.composing = false;
                Action::Default { release: false }
            }
            WM_IME_COMPOSITION if lparam.cast_unsigned() & GCS_RESULTSTR as usize != 0 => Action::Result,
            WM_IME_COMPOSITION | WM_IME_SETCONTEXT => Action::Default { release: false },
            WM_KILLFOCUS => {
                *self = Self::default();
                Action::Sdl
            }
            WM_UNICHAR if wparam == UNICODE_NOCHAR => Action::Probe,
            WM_UNICHAR => {
                let text = u32::try_from(wparam).ok().and_then(char::from_u32)
                    .map(|ch| self.utf16.normalized(&ch.to_string())).unwrap_or_default();
                if text.is_empty() { Action::Consume } else { Action::Text(text) }
            }
            WM_CHAR | WM_IME_CHAR => {
                let unit = wparam as u16;
                // TranslateMessage's WM_CHAR time is unrelated to the key's time. A physical
                // scan code, not timestamp equality, keeps those USB keys from being sent twice.
                let synthetic = scan == 0 && (self.packet || unit >= 0x80 || lparam == 0);
                if message == WM_CHAR && !synthetic {
                    return if self.composing { Action::Consume } else { Action::Sdl };
                }
                let text = self.utf16.unit(unit);
                if text.is_empty() { Action::Consume } else { Action::Text(text) }
            }
            _ => Action::Sdl,
        }
    }
}

struct Window {
    previous: isize,
    input: Input,
    active: bool,
}

thread_local! {
    static WINDOWS: RefCell<HashMap<usize, Window>> = RefCell::new(HashMap::new());
}

/// Restores SDL's removed default context and catches sent as well as queued IME messages.
///
/// # Safety
/// `hwnd` is a live SDL window of this UI thread.
pub(super) unsafe fn enable_window(hwnd: HWND) -> bool {
    if !enabled() {
        return false;
    }
    if WINDOWS.with(|windows| windows.borrow().contains_key(&(hwnd as usize))) {
        return true;
    }
    // SAFETY: the window is this thread's, and the replacement keeps and calls SDL's procedure.
    let previous = unsafe { SetWindowLongPtrW(hwnd, GWLP_WNDPROC, window_proc as *const () as isize) };
    if previous == 0 {
        log::warn!(target: "reims_vgpu_window", "host text bridge: window subclass failed: {}", io::Error::last_os_error());
        return false;
    }
    WINDOWS.with(|windows| {
        windows.borrow_mut().insert(hwnd as usize, Window { previous, input: Input::default(), active: true });
    });
    // SDL removes the first window's context before returning it. Merely skipping our own
    // disable would not restore it. IACE_DEFAULT ignores hIMC and restores Windows' context.
    // SAFETY: the window is this thread's, and the default context belongs to Windows.
    if !unsafe { restore_context(hwnd) } {
        log::warn!(target: "reims_vgpu_window", "host text bridge: the default IME context was not restored; injected Unicode remains available");
    }
    true
}

/// Restores the system-owned context even when SDL already associated no context.
unsafe fn restore_context(hwnd: HWND) -> bool {
    // SAFETY: the caller's live window, on its owning thread. IACE_DEFAULT ignores hIMC.
    unsafe { ImmAssociateContextEx(hwnd, null_mut(), IACE_DEFAULT) != 0 }
}

/// Reads one complete result before DefWindowProc can turn it into WM_IME_CHAR messages.
unsafe fn result(hwnd: HWND) -> io::Result<String> {
    // SAFETY: the window is live on its owning thread.
    let context = unsafe { ImmGetContext(hwnd) };
    if context.is_null() {
        return Err(io::Error::other("no IME context for the committed result"));
    }
    let read = (|| {
        // SAFETY: a query of this context's byte length, with no output buffer.
        let bytes = unsafe { ImmGetCompositionStringW(context, GCS_RESULTSTR, null_mut(), 0) };
        if bytes < 0 || bytes as usize > MAX_COMPOSITION_BYTES || bytes % 2 != 0 {
            return Err(io::Error::other("invalid IME result length"));
        }
        let mut units = vec![0u16; bytes as usize / 2];
        if bytes != 0 {
            // SAFETY: units holds exactly the queried byte length and the context stays held.
            let copied = unsafe { ImmGetCompositionStringW(context, GCS_RESULTSTR, units.as_mut_ptr().cast(), bytes as u32) };
            if copied != bytes {
                return Err(io::Error::other("the IME result changed while being read"));
            }
        }
        String::from_utf16(&units).map_err(|_| io::Error::other("invalid UTF-16 IME result"))
    })();
    // SAFETY: the context acquired above, returned once, on the same thread.
    unsafe { ImmReleaseContext(hwnd, context) };
    read
}

unsafe extern "system" fn window_proc(hwnd: HWND, message: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    let route = WINDOWS.with(|windows| {
        let mut windows = windows.borrow_mut();
        let window = windows.get_mut(&(hwnd as usize))?;
        let disable = window.active && !enabled();
        if disable {
            window.active = false;
            window.input = Input::default();
        }
        let action = if window.active { window.input.route(message, wparam, lparam) } else { Action::Sdl };
        let previous = window.previous;
        if message == WM_NCDESTROY {
            windows.remove(&(hwnd as usize));
        }
        Some((previous, action, disable))
    });
    let Some((previous, action, disable)) = route else {
        // SAFETY: Windows supplied these parameters; there is no library procedure to delegate to.
        return unsafe { DefWindowProcW(hwnd, message, wparam, lparam) };
    };
    // No RefCell borrow spans a Win32 call: IME/default procedures may send another message.
    if disable {
        super::super::sdl_thread::sdl::modal_loop_started(hwnd);
        // SAFETY: this callback runs on the window's thread; restore the no-bridge IME policy.
        unsafe { ImmAssociateContextEx(hwnd, null_mut(), 0) };
    }
    match action {
        Action::Probe => return 1,
        Action::Consume => return 0,
        Action::Default { release } => {
            if release {
                super::super::sdl_thread::sdl::modal_loop_started(hwnd);
            }
            // SAFETY: the default IME receives the original message, without SDL sending its
            // composing scan code to the guest. TranslateMessage already ran in SDL's pump.
            return unsafe { DefWindowProcW(hwnd, message, wparam, lparam) };
        }
        Action::Text(text) => {
            super::super::sdl_thread::sdl::modal_loop_started(hwnd);
            if BRIDGE.get().is_some_and(|bridge| bridge.enqueue(text)) {
                return 0;
            }
        }
        Action::Result => {
            // SAFETY: a committed result for this window, on its owning thread.
            match unsafe { result(hwnd) } {
                Ok(text) => {
                    let text = WINDOWS.with(|windows| {
                        let mut windows = windows.borrow_mut();
                        let window = windows.get_mut(&(hwnd as usize))?;
                        window.input.utf16.high = None;
                        Some(window.input.utf16.normalized(&text))
                    }).unwrap_or_default();
                    super::super::sdl_thread::sdl::modal_loop_started(hwnd);
                    if text.is_empty() || BRIDGE.get().is_some_and(|bridge| bridge.enqueue(text)) {
                        return 0;
                    }
                }
                Err(error) => {
                    // Default processing generates WM_IME_CHAR; this subclass handles those.
                    log::warn!(target: "reims_vgpu_window", "host text bridge: {error}; using IME character messages");
                    // SAFETY: the default IME receives the unconsumed composition result.
                    return unsafe { DefWindowProcW(hwnd, message, wparam, lparam) };
                }
            }
        }
        Action::Sdl => {}
    }
    // SAFETY: previous came from this live window's GWLP_WNDPROC, with WNDPROC's documented ABI.
    let previous: WNDPROC = Some(unsafe { std::mem::transmute::<isize, unsafe extern "system" fn(HWND, u32, WPARAM, LPARAM) -> LRESULT>(previous) });
    // SAFETY: SDL's original procedure receives the original message and parameters.
    unsafe { CallWindowProcW(previous, hwnd, message, wparam, lparam) }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;
    use std::net::TcpListener;

    #[test]
    fn physical_characters_are_not_forwarded_again() {
        let mut input = Input::default();
        let scan = 0x1E << 16;
        assert_eq!(input.route(WM_KEYDOWN, b'A' as usize, scan), Action::Sdl);
        assert_eq!(input.route(WM_CHAR, b'a' as usize, scan), Action::Sdl);
        assert_eq!(input.route(WM_KEYUP, b'A' as usize, scan), Action::Sdl);
    }

    #[test]
    fn injected_unicode_and_complete_surrogate_pairs_are_forwarded_once() {
        let mut input = Input::default();
        assert_eq!(input.route(WM_KEYDOWN, VK_PACKET, 0), Action::Default { release: true });
        assert_eq!(input.route(WM_CHAR, 0xD83D, 0), Action::Consume);
        assert_eq!(input.route(WM_CHAR, 0xDE00, 0), Action::Text("😀".into()));
        assert_eq!(input.route(WM_KEYUP, VK_PACKET, 0), Action::Default { release: false });
        assert_eq!(input.route(WM_UNICHAR, UNICODE_NOCHAR, 0), Action::Probe);
        assert_eq!(input.route(WM_UNICHAR, '中' as usize, 0), Action::Text("中".into()));
    }

    #[test]
    fn composition_keeps_its_keys_and_release_chord_modifiers_separate() {
        let mut input = Input::default();
        assert_eq!(input.route(WM_IME_STARTCOMPOSITION, 0, 0), Action::Default { release: true });
        let scan = 0x1C << 16;
        assert_eq!(input.route(WM_KEYDOWN, 0x0D, scan), Action::Default { release: false });
        assert_eq!(input.route(WM_CHAR, 0x0D, scan), Action::Consume);
        assert_eq!(input.route(WM_KEYDOWN, 0x11, 0x1D << 16), Action::Sdl);
        assert_eq!(input.route(WM_IME_COMPOSITION, 0, GCS_RESULTSTR as isize), Action::Result);
        assert_eq!(input.route(WM_IME_ENDCOMPOSITION, 0, 0), Action::Default { release: false });
        assert_eq!(input.route(WM_KEYUP, 0x0D, scan), Action::Default { release: false });
        assert_eq!(input.route(WM_KEYDOWN, b'A' as usize, 0x1E << 16), Action::Sdl);
    }

    #[test]
    fn utf16_survives_bursts_and_crlf_becomes_one_newline() {
        let mut decoder = Utf16::default();
        assert_eq!(decoder.unit(0xD83D), "");
        assert_eq!(decoder.unit(0xDE00), "😀");
        assert_eq!(decoder.unit(0x0D), "\n");
        assert_eq!(decoder.unit(0x0A), "");
        assert_eq!(decoder.normalized("中\r\n文\t"), "中\n文\t");
    }

    #[test]
    fn only_loopback_endpoints_without_header_injection_are_accepted() {
        assert_eq!(endpoint("http://127.0.0.1:1234").unwrap().1, "/v1/host-text");
        for bad in ["http://localhost:1234/", "http://127.0.0.2:1234/", "http://127.0.0.1:0/", "http://127.0.0.1:1234/x\r\nBad:yes"] {
            assert!(endpoint(bad).is_none(), "{bad:?}");
        }
    }

    #[test]
    fn an_ime_context_removed_by_sdl_can_be_restored_for_the_first_window() {
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            CreateWindowExW, DestroyWindow, GetSystemMetrics, SM_IMMENABLED, WS_OVERLAPPEDWINDOW,
        };
        let class: Vec<u16> = "STATIC\0".encode_utf16().collect();
        // SAFETY: the system's class, terminated UTF-16, no parent/menu/data and no visible flag.
        let hwnd = unsafe { CreateWindowExW(0, class.as_ptr(), std::ptr::null(), WS_OVERLAPPEDWINDOW,
            0, 0, 320, 200, null_mut(), null_mut(), null_mut(), std::ptr::null()) };
        assert!(!hwnd.is_null());
        // SAFETY: this thread's hidden window, as for SDL's removal of its input context.
        unsafe { ImmAssociateContextEx(hwnd, null_mut(), 0) };
        // SAFETY: the same live window.
        assert!(!unsafe { super::super::has_input_context(hwnd) });
        // SAFETY: the same live window and a system metric available from any thread.
        let restored = unsafe { restore_context(hwnd) };
        if unsafe { GetSystemMetrics(SM_IMMENABLED) } != 0 {
            assert!(restored, "the system did not restore the default context");
            // SAFETY: the same live window, whose restored context stays owned by Windows.
            assert!(unsafe { super::super::has_input_context(hwnd) });
        }
        // SAFETY: the hidden window made on this thread; no input context is owned by the test.
        unsafe { DestroyWindow(hwnd) };
    }

    #[test]
    fn a_full_or_stopped_worker_does_not_claim_delivery() {
        let (sender, receiver) = mpsc::sync_channel(1);
        let bridge = Bridge { sender, healthy: Arc::new(AtomicBool::new(true)) };
        assert!(bridge.enqueue("first".into()));
        assert!(!bridge.enqueue("second".into()));
        assert!(!bridge.healthy.load(Ordering::Acquire));
        assert_eq!(receiver.recv().unwrap(), "first");
        let (sender, receiver) = mpsc::sync_channel(1);
        drop(receiver);
        let bridge = Bridge { sender, healthy: Arc::new(AtomicBool::new(true)) };
        assert!(!bridge.enqueue("closed".into()));
    }

    #[test]
    fn forwarding_checks_the_http_acknowledgement_and_utf8_length() {
        for status in [202, 401] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let addr = listener.local_addr().unwrap();
            let server = std::thread::spawn(move || {
                let (mut stream, _) = listener.accept().unwrap();
                stream.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
                let mut reader = BufReader::new(stream.try_clone().unwrap());
                let mut header = String::new();
                let mut length = 0;
                loop {
                    header.clear();
                    reader.read_line(&mut header).unwrap();
                    if header == "\r\n" { break; }
                    if let Some(value) = header.strip_prefix("Content-Length: ") {
                        length = value.trim().parse::<usize>().unwrap();
                    }
                }
                let mut body = vec![0; length];
                reader.read_exact(&mut body).unwrap();
                assert_eq!(body, "中😀".as_bytes());
                write!(stream, "HTTP/1.1 {status} test\r\nContent-Length: 0\r\n\r\n").unwrap();
            });
            assert_eq!(post(addr, "/v1/host-text", "test-token", "中😀").is_ok(), status == 202);
            server.join().unwrap();
        }
    }
}
