use assert_cmd::{cargo, Command};
use serde_json::{json, Value};
use std::{
    fs,
    io::{Read, Write},
    net::TcpListener,
    path::Path,
    thread,
};

fn setup(port: u16, runs: Option<bool>, token: bool) -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    let service = dir.path().join("local-service");
    fs::create_dir_all(&service).unwrap();
    let capability = runs
        .map(|value| format!("runs: {value}\n"))
        .unwrap_or_default();
    fs::write(
        service.join("service.yaml"),
        format!("name: example\n{capability}server:\n  command: [true]\n"),
    )
    .unwrap();
    let home = dir.path().join("home/.doubleagent");
    fs::create_dir_all(&home).unwrap();
    let token_path = dir.path().join("control-token");
    if token {
        fs::write(&token_path, "test-control-token\n").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&token_path, fs::Permissions::from_mode(0o600)).unwrap();
        }
    }
    fs::write(
        home.join("state.json"),
        json!({"services":{"example":{
            "pid":std::process::id(), "port":port, "started_at":"0", "service_path":service,
            "control_token_file":if token { Some(token_path) } else { None }
        }}})
        .to_string(),
    )
    .unwrap();
    dir
}

fn command(dir: &Path) -> Command {
    let mut cmd = cargo::cargo_bin_cmd!("doubleagent");
    cmd.current_dir(dir).env("HOME", dir.join("home"));
    cmd
}

fn serve(status: &'static str, body: Value) -> (u16, thread::JoinHandle<String>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let handle = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let mut bytes = Vec::new();
        let mut buffer = [0_u8; 4096];
        loop {
            let n = stream.read(&mut buffer).unwrap();
            if n == 0 {
                break;
            }
            bytes.extend_from_slice(&buffer[..n]);
            if let Some(end) = bytes.windows(4).position(|w| w == b"\r\n\r\n") {
                let headers = String::from_utf8_lossy(&bytes[..end]);
                let length = headers
                    .lines()
                    .find_map(|line| {
                        line.to_ascii_lowercase()
                            .strip_prefix("content-length: ")
                            .and_then(|v| v.parse::<usize>().ok())
                    })
                    .unwrap_or(0);
                if bytes.len() >= end + 4 + length {
                    break;
                }
            }
        }
        let response_body = body.to_string();
        write!(stream, "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{response_body}", response_body.len()).unwrap();
        String::from_utf8(bytes).unwrap()
    });
    (port, handle)
}

// A request gets a real protocol rejection, so the unfixed CLI cannot hang.
fn reject_requests(listener: TcpListener) -> thread::JoinHandle<usize> {
    thread::spawn(move || {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(1);
        let mut requests = 0;
        while std::time::Instant::now() < deadline {
            match listener.accept() {
                Ok((mut stream, _)) => {
                    stream
                        .set_read_timeout(Some(std::time::Duration::from_secs(1)))
                        .unwrap();
                    let mut buffer = [0; 4096];
                    let _ = stream.read(&mut buffer);
                    let _ = stream.write_all(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                    requests += 1;
                }
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    thread::sleep(std::time::Duration::from_millis(10));
                }
                Err(error) => panic!("{error}"),
            }
        }
        requests
    })
}

#[test]
fn isolated_reset_requires_run_id_before_sending_a_request() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    listener.set_nonblocking(true).unwrap();
    let dir = setup(listener.local_addr().unwrap().port(), Some(true), false);
    let requests = reject_requests(listener);
    // The implicit "all running" form must have the same protection.
    for args in [vec!["reset", "example"], vec!["reset"]] {
        command(dir.path())
            .args(args)
            .assert()
            .failure()
            .stderr(predicates::str::contains(
                "this service isolates runs; pass --run-id",
            ));
    }
    assert_eq!(requests.join().unwrap(), 0);
}

#[test]
fn isolated_reset_sends_run_id_and_control_token() {
    let (port, request) = serve("200 OK", json!({"reset":true}));
    let dir = setup(port, Some(true), true);
    command(dir.path())
        .args(["reset", "example", "--run-id", "run-123"])
        .assert()
        .success();
    let request = request.join().unwrap();
    assert!(request.starts_with("POST /_doubleagent/reset "));
    assert!(request
        .to_ascii_lowercase()
        .contains("x-doubleagent-control-token: test-control-token"));
    let body: Value = serde_json::from_str(request.split_once("\r\n\r\n").unwrap().1).unwrap();
    assert_eq!(body, json!({"run_id":"run-123"}));
}

#[test]
fn nonisolated_reset_keeps_bodyless_request() {
    for runs in [None, Some(false)] {
        let (port, request) = serve("200 OK", json!({"reset":true}));
        let dir = setup(port, runs, false);
        command(dir.path())
            .args(["reset", "example"])
            .assert()
            .success();
        let request = request.join().unwrap();
        assert!(request.starts_with("POST /_doubleagent/reset "));
        assert_eq!(request.split_once("\r\n\r\n").unwrap().1, "");
    }
}

#[test]
fn empty_run_ids_are_rejected_without_a_request() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    listener.set_nonblocking(true).unwrap();
    let dir = setup(listener.local_addr().unwrap().port(), Some(true), false);
    let requests = reject_requests(listener);
    for id in ["", "   "] {
        command(dir.path())
            .args(["reset", "example", "--run-id", id])
            .assert()
            .failure()
            .stderr(predicates::str::contains("--run-id"));
    }
    assert_eq!(requests.join().unwrap(), 0);
}
