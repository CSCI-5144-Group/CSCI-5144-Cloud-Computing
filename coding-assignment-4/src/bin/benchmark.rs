//! Three independent HTTP/1.1 connection groups with deterministic key routing.
use bytes::Bytes;
use hyper::{
    body::to_bytes,
    client::conn::{self, SendRequest},
    header,
    server::conn::Http,
    service::service_fn,
    Body, Method, Request, StatusCode, Uri,
};
use kv4::{handle, owner, Store, NODES};
use std::{
    convert::Infallible,
    net::SocketAddr,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncRead, AsyncWrite},
    net::TcpStream,
    task::JoinHandle,
    time::timeout,
};

const TIMEOUT: Duration = Duration::from_secs(3);
type Result<T> = std::result::Result<T, String>;

#[derive(Clone)]
enum Endpoint {
    Tcp(SocketAddr),
    // Explicit test-only transport. Never comparable to TCP/network results.
    Memory(Arc<Store>),
}

async fn handshake<T: AsyncRead + AsyncWrite + Unpin + Send + 'static>(
    stream: T,
) -> Result<SendRequest<Body>> {
    let (sender, connection) = conn::handshake(stream).await.map_err(|e| e.to_string())?;
    tokio::spawn(async move {
        let _ = connection.await;
    });
    Ok(sender)
}

async fn connect(endpoint: &Endpoint) -> Result<SendRequest<Body>> {
    timeout(TIMEOUT, async {
        match endpoint {
            Endpoint::Tcp(addr) => {
                let stream = TcpStream::connect(addr).await.map_err(|e| e.to_string())?;
                stream.set_nodelay(true).map_err(|e| e.to_string())?;
                handshake(stream).await
            }
            Endpoint::Memory(store) => {
                let (client, server) = tokio::io::duplex(65536);
                let store = Arc::clone(store);
                tokio::spawn(async move {
                    let service = service_fn(move |req| {
                        let store = Arc::clone(&store);
                        async move { Ok::<_, Infallible>(handle(&store, req).await) }
                    });
                    let _ = Http::new()
                        .http1_only(true)
                        .serve_connection(server, service)
                        .await;
                });
                handshake(client).await
            }
        }
    })
    .await
    .map_err(|_| "connection timeout".to_string())?
}

async fn request(
    sender: &mut SendRequest<Body>,
    method: Method,
    uri: &Uri,
    payload: &Bytes,
    host: &str,
) -> Result<()> {
    let is_get = method == Method::GET;
    timeout(TIMEOUT, async {
        let mut builder = Request::builder()
            .method(method)
            .uri(uri.clone())
            .header(header::HOST, host);
        let body = if is_get {
            Body::empty()
        } else {
            builder = builder.header(header::CONTENT_TYPE, "application/json");
            Body::from(payload.clone())
        };
        let req = builder.body(body).map_err(|e| e.to_string())?;
        // Wait for the connection to accept a request; include this wait in latency.
        std::future::poll_fn(|cx| sender.poll_ready(cx))
            .await
            .map_err(|e| e.to_string())?;
        let response = sender.send_request(req).await.map_err(|e| e.to_string())?;
        let status = response.status();
        let bytes = to_bytes(response.into_body())
            .await
            .map_err(|e| e.to_string())?;
        if status != StatusCode::OK {
            return Err(format!("{uri}: HTTP {status}"));
        }
        let expected = if is_get {
            payload.as_ref()
        } else {
            b"\x7b\"ok\":true\x7d"
        };
        if bytes.as_ref() != expected {
            return Err(format!("{uri}: incorrect response"));
        }
        Ok(())
    })
    .await
    .map_err(|_| format!("{uri}: request timeout"))?
}

#[derive(Clone, Copy, PartialEq)]
enum Mode {
    Mixed,
    Set,
    Get,
}
impl Mode {
    fn name(self) -> &'static str {
        match self {
            Self::Mixed => "mixed",
            Self::Set => "set",
            Self::Get => "get",
        }
    }
}

#[derive(Default)]
struct Stats {
    attempts: u64,
    ok: u64,
    errors: u64,
    set: u64,
    get: u64,
    latency_ns: u128,
    success_ns: u128,
    first_error: Option<String>,
}
impl Stats {
    fn record(&mut self, method: &Method, elapsed: Duration, result: Result<()>) -> bool {
        self.attempts += 1;
        if method == Method::GET {
            self.get += 1;
        } else {
            self.set += 1;
        }
        self.latency_ns += elapsed.as_nanos();
        match result {
            Ok(()) => {
                self.ok += 1;
                self.success_ns += elapsed.as_nanos();
                true
            }
            Err(e) => {
                self.errors += 1;
                if self.first_error.is_none() {
                    self.first_error = Some(e);
                }
                false
            }
        }
    }

    fn merge(&mut self, other: &Self) {
        self.attempts += other.attempts;
        self.ok += other.ok;
        self.errors += other.errors;
        self.set += other.set;
        self.get += other.get;
        self.latency_ns += other.latency_ns;
        self.success_ns += other.success_ns;
        if self.first_error.is_none() {
            self.first_error = other.first_error.clone();
        }
    }
}

struct Lane {
    node: usize,
    host: String,
    keys: Vec<Uri>,
    cursor: usize,
    sender: SendRequest<Body>,
    values: [Bytes; 2],
}
impl Lane {
    async fn seed(&mut self) -> Result<()> {
        for uri in &self.keys {
            request(
                &mut self.sender,
                Method::POST,
                uri,
                &self.values[0],
                &self.host,
            )
            .await?;
        }
        Ok(())
    }

    // Set-only runs must prove their final writes actually reached the store.
    // This verification is deliberately outside the timed interval.
    async fn verify_writes(mut self) -> Result<()> {
        let count = self.keys.len();
        for (index, uri) in self.keys.iter().enumerate() {
            let visits = if self.cursor > index {
                (self.cursor - 1 - index) / count + 1
            } else {
                0
            };
            request(
                &mut self.sender,
                Method::GET,
                uri,
                &self.values[visits % 2],
                &self.host,
            )
            .await?;
        }
        Ok(())
    }

    async fn run(
        mut self,
        start: Instant,
        duration: Duration,
        mode: Mode,
    ) -> (Self, Stats, Instant) {
        tokio::time::sleep_until(start.into()).await;
        let deadline = start + duration;
        let mut stats = Stats::default();
        while Instant::now() < deadline {
            let uri = &self.keys[self.cursor % self.keys.len()];
            // Mixed mode performs a complete SET/GET pair, and changes values on each pass.
            let value = if mode == Mode::Get {
                &self.values[0]
            } else {
                &self.values[(self.cursor / self.keys.len() + 1) % 2]
            };
            let mut ok = true;
            if mode != Mode::Get {
                let t = Instant::now();
                let result = request(&mut self.sender, Method::POST, uri, value, &self.host).await;
                ok = stats.record(&Method::POST, t.elapsed(), result);
            }
            if mode != Mode::Set {
                let t = Instant::now();
                let result = request(&mut self.sender, Method::GET, uri, value, &self.host).await;
                ok = stats.record(&Method::GET, t.elapsed(), result) && ok;
            }
            self.cursor += 1;
            // Fail fast instead of producing inflated counts of immediate connection errors.
            if !ok {
                break;
            }
        }
        (self, stats, Instant::now())
    }
}

struct Config {
    endpoints: [SocketAddr; NODES],
    workers: usize,
    threads: usize,
    keys: usize,
    bytes: usize,
    seconds: f64,
    warmup: f64,
    mode: Mode,
    memory: bool,
}
impl Config {
    fn parse() -> Result<Self> {
        let mut cfg = Self {
            endpoints: [
                "127.0.0.1:18081".parse().unwrap(),
                "127.0.0.1:18082".parse().unwrap(),
                "127.0.0.1:18083".parse().unwrap(),
            ],
            workers: 24,
            threads: 3,
            keys: 30000,
            bytes: 128,
            seconds: 10.0,
            warmup: 2.0,
            mode: Mode::Mixed,
            memory: false,
        };
        let mut iter = std::env::args().skip(1);
        while let Some(flag) = iter.next() {
            if flag == "--in-memory-test" {
                cfg.memory = true;
                continue;
            }
            if flag == "--help" {
                println!("benchmark [--nodes IP:PORT,IP:PORT,IP:PORT] [--workers 24] [--threads 3] [--keys 30000] [--bytes 128] [--seconds 10] [--warmup 2] [--mode mixed|set|get] [--in-memory-test]");
                std::process::exit(0);
            }
            let val = iter
                .next()
                .ok_or_else(|| format!("missing value for {flag}"))?;
            let invalid = || format!("invalid value for {flag}: {val}");
            match flag.as_str() {
                "--nodes" => {
                    let list: Vec<SocketAddr> = val
                        .split(',')
                        .map(str::parse)
                        .collect::<std::result::Result<_, _>>()
                        .map_err(|_| invalid())?;
                    cfg.endpoints = list.try_into().map_err(|_| invalid())?;
                }
                "--workers" => cfg.workers = val.parse().map_err(|_| invalid())?,
                "--threads" => cfg.threads = val.parse().map_err(|_| invalid())?,
                "--keys" => cfg.keys = val.parse().map_err(|_| invalid())?,
                "--bytes" => cfg.bytes = val.parse().map_err(|_| invalid())?,
                "--seconds" => cfg.seconds = val.parse().map_err(|_| invalid())?,
                "--warmup" => cfg.warmup = val.parse().map_err(|_| invalid())?,
                "--mode" => {
                    cfg.mode = match val.as_str() {
                        "mixed" => Mode::Mixed,
                        "set" => Mode::Set,
                        "get" => Mode::Get,
                        _ => return Err(invalid()),
                    }
                }
                _ => return Err(format!("unknown flag {flag}")),
            }
        }
        if cfg.workers < NODES
            || cfg.workers % NODES != 0
            || cfg.workers > 1536
            || cfg.threads == 0
            || cfg.threads > 256
            || cfg.keys < cfg.workers
            || cfg.keys > 10_000_000
            || cfg.bytes == 0
            || cfg.bytes > 1_000_000
            || !cfg.seconds.is_finite()
            || cfg.seconds <= 0.0
            || cfg.seconds > 3600.0
            || !cfg.warmup.is_finite()
            || cfg.warmup < 0.0
            || cfg.warmup > 3600.0
            || cfg.endpoints[0] == cfg.endpoints[1]
            || cfg.endpoints[0] == cfg.endpoints[2]
            || cfg.endpoints[1] == cfg.endpoints[2]
        {
            return Err("use three distinct nodes, workers divisible by 3 (3..1536), threads 1..256, workers <= keys <= 10000000, bytes 1..1000000, duration >0..3600 and warmup 0..3600".into());
        }
        Ok(cfg)
    }
}

async fn phase(
    lanes: Vec<Lane>,
    duration: Duration,
    mode: Mode,
) -> Result<(Vec<Lane>, [Stats; NODES], f64)> {
    let start = Instant::now() + Duration::from_millis(50);
    let jobs: Vec<_> = lanes
        .into_iter()
        .map(|lane| tokio::spawn(lane.run(start, duration, mode)))
        .collect();
    let mut lanes = Vec::with_capacity(jobs.len());
    let mut stats: [Stats; NODES] = std::array::from_fn(|_| Stats::default());
    let mut end = start;
    for job in jobs {
        let (lane, row, finished) = job.await.map_err(|e| e.to_string())?;
        end = end.max(finished);
        stats[lane.node].merge(&row);
        lanes.push(lane);
    }
    Ok((lanes, stats, end.duration_since(start).as_secs_f64()))
}

async fn benchmark(cfg: Config) -> Result<()> {
    let mut partitions: Vec<Vec<Uri>> = (0..cfg.workers).map(|_| Vec::new()).collect();
    let per_node = cfg.workers / NODES;
    let mut counts = [0; NODES];
    for index in 0..cfg.keys {
        let key = format!("key-{index:08}");
        let node = owner(&key);
        let lane = node * per_node + counts[node] % per_node;
        counts[node] += 1;
        partitions[lane].push(format!("/{key}").parse().unwrap());
    }
    if partitions.iter().any(Vec::is_empty) {
        return Err("empty worker key partition; increase --keys".into());
    }
    eprintln!(
        "Key distribution: {counts:?}; {} connections per node",
        per_node
    );
    let endpoints: [Endpoint; NODES] = std::array::from_fn(|n| {
        if cfg.memory {
            Endpoint::Memory(Arc::new(Store::new(n)))
        } else {
            Endpoint::Tcp(cfg.endpoints[n])
        }
    });
    let values = [b'A', b'B'].map(|c| {
        Bytes::from(format!(
            r#"{{"value":"{}"}}"#,
            (c as char).to_string().repeat(cfg.bytes)
        ))
    });
    let mut pending: Vec<JoinHandle<Result<Lane>>> = Vec::new();
    for (i, keys) in partitions.into_iter().enumerate() {
        let node = i / per_node;
        let endpoint = endpoints[node].clone();
        let values = values.clone();
        let host = cfg.endpoints[node].to_string();
        pending.push(tokio::spawn(async move {
            let sender = connect(&endpoint).await?;
            let mut lane = Lane {
                node,
                host,
                keys,
                cursor: 0,
                sender,
                values,
            };
            lane.seed().await?;
            Ok(lane)
        }));
    }
    let mut lanes = Vec::new();
    for job in pending {
        lanes.push(job.await.map_err(|e| e.to_string())??);
    }
    if cfg.warmup > 0.0 {
        let (warmed, stats, _) =
            phase(lanes, Duration::from_secs_f64(cfg.warmup), cfg.mode).await?;
        if let Some(e) = stats.iter().find_map(|s| s.first_error.as_ref()) {
            return Err(format!("warmup failed: {e}"));
        }
        lanes = warmed;
    }
    let (lanes, rows, elapsed) =
        phase(lanes, Duration::from_secs_f64(cfg.seconds), cfg.mode).await?;
    let mut total = Stats::default();
    for (n, stats) in rows.iter().enumerate() {
        eprintln!(
            "Node {n}: {} successful, {} errors, {:.0} ops/s",
            stats.ok,
            stats.errors,
            stats.ok as f64 / elapsed
        );
        if let Some(e) = &stats.first_error {
            eprintln!("Node {n} first error: {e}");
        }
        total.merge(stats);
    }
    let error_rate = 100.0 * total.errors as f64 / total.attempts.max(1) as f64;
    let mean_ms = if total.attempts == 0 {
        f64::NAN
    } else {
        total.latency_ns as f64 / total.attempts as f64 / 1e6
    };
    let success_ms = if total.ok == 0 {
        f64::NAN
    } else {
        total.success_ns as f64 / total.ok as f64 / 1e6
    };
    // stdout is machine-readable; stderr is the human-readable progress log.
    println!("transport,mode,connections,client_threads,keys,value_bytes,seconds,attempts,successful,errors,set_attempts,get_attempts,throughput_ops_s,mean_latency_ms,success_mean_ms,error_rate_pct,node0_ok,node1_ok,node2_ok");
    println!(
        "{},{},{},{},{},{},{:.6},{},{},{},{},{},{:.2},{:.6},{:.6},{:.4},{},{},{}",
        if cfg.memory {
            "in_memory_test"
        } else {
            "tcp_http1"
        },
        cfg.mode.name(),
        cfg.workers,
        cfg.threads,
        cfg.keys,
        cfg.bytes,
        elapsed,
        total.attempts,
        total.ok,
        total.errors,
        total.set,
        total.get,
        total.ok as f64 / elapsed,
        mean_ms,
        success_ms,
        error_rate,
        rows[0].ok,
        rows[1].ok,
        rows[2].ok
    );
    if total.errors != 0 || rows.iter().any(|s| s.ok == 0) {
        Err("invalid benchmark: failures or an idle node".into())
    } else {
        if cfg.mode == Mode::Set {
            let checks: Vec<_> = lanes
                .into_iter()
                .map(|lane| tokio::spawn(lane.verify_writes()))
                .collect();
            for task in checks {
                task.await
                    .map_err(|e| e.to_string())?
                    .map_err(|e| format!("set-only postflight verification failed: {e}"))?;
            }
        }
        Ok(())
    }
}

fn main() {
    let result = Config::parse().and_then(|cfg| {
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(cfg.threads)
            .enable_all()
            .build()
            .map_err(|e| e.to_string())?;
        runtime.block_on(benchmark(cfg))
    });
    if let Err(e) = result {
        eprintln!("benchmark: {e}");
        std::process::exit(1);
    }
}
