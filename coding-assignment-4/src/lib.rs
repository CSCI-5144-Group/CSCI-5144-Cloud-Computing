//! Fixed three-way sharding and an in-memory HTTP key-value store.
use bytes::{Bytes, BytesMut};
use hyper::body::HttpBody;
use hyper::{header, Body, Method, Request, Response, StatusCode};
use serde::Deserialize;
use serde_json::value::RawValue;
use std::{collections::HashMap, sync::RwLock};

pub const NODES: usize = 3;
const SHARDS: usize = 64;
const MAX_BODY: usize = 1024 * 1024;

// Stable FNV-1a; routing is identical across clients, nodes and restarts.
pub fn hash(key: &str) -> u64 {
    key.as_bytes().iter().fold(0xcbf29ce484222325, |h, b| {
        (h ^ u64::from(*b)).wrapping_mul(0x100000001b3)
    })
}

pub fn owner(key: &str) -> usize {
    (hash(key) % NODES as u64) as usize
}

type Bucket = RwLock<HashMap<String, Bytes>>;

pub struct Store {
    node: usize,
    buckets: [Bucket; SHARDS],
}

impl Store {
    pub fn new(node: usize) -> Self {
        assert!(node < NODES);
        Self {
            node,
            buckets: std::array::from_fn(|_| RwLock::new(HashMap::new())),
        }
    }

    fn bucket(&self, key: &str) -> &Bucket {
        &self.buckets[((hash(key) >> 8) as usize) % SHARDS]
    }

    fn get(&self, key: &str) -> Option<Bytes> {
        self.bucket(key).read().unwrap().get(key).cloned()
    }

    fn set(&self, key: &str, value: Bytes) {
        let mut bucket = self.bucket(key).write().unwrap();
        // Avoid allocating a key when updating an existing record.
        if let Some(previous) = bucket.get_mut(key) {
            *previous = value;
        } else {
            bucket.insert(key.to_owned(), value);
        }
    }

    fn delete(&self, key: &str) -> bool {
        self.bucket(key).write().unwrap().remove(key).is_some()
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SetBody<'a> {
    #[serde(borrow)]
    value: &'a RawValue,
}

fn reply(status: StatusCode, body: impl Into<Body>) -> Response<Body> {
    Response::builder()
        .status(status)
        .header(header::CONTENT_TYPE, "application/json")
        .body(body.into())
        .unwrap()
}

fn error(status: StatusCode, body: &'static str) -> Response<Body> {
    reply(status, body)
}

// Read the body once; common small requests arrive in a single chunk.
async fn read_body(mut body: Body) -> Result<Bytes, StatusCode> {
    if body.size_hint().lower() > MAX_BODY as u64 {
        return Err(StatusCode::PAYLOAD_TOO_LARGE);
    }
    let first = match body.data().await {
        Some(Ok(chunk)) => chunk,
        Some(Err(_)) => return Err(StatusCode::BAD_REQUEST),
        None => return Ok(Bytes::new()),
    };
    if first.len() > MAX_BODY {
        return Err(StatusCode::PAYLOAD_TOO_LARGE);
    }
    if body.is_end_stream() {
        return Ok(first);
    }
    let mut bytes = BytesMut::from(first.as_ref());
    while let Some(chunk) = body.data().await {
        let chunk = chunk.map_err(|_| StatusCode::BAD_REQUEST)?;
        if bytes.len() + chunk.len() > MAX_BODY {
            return Err(StatusCode::PAYLOAD_TOO_LARGE);
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(bytes.freeze())
}

// A SET stores validated JSON bytes; GET clones a reference-counted buffer,
// rather than serializing the same value again. Acknowledgments follow writes.
pub async fn handle(store: &Store, req: Request<Body>) -> Response<Body> {
    if req.method() == Method::GET && req.uri().path() == "/_health" {
        return reply(
            StatusCode::OK,
            format!(r#"{{"node":{},"status":"ok"}}"#, store.node),
        );
    }
    let (parts, body) = req.into_parts();
    let key = parts.uri.path().strip_prefix('/').unwrap_or("");
    // A deliberately restricted key alphabet avoids ambiguous URL encodings.
    if key.is_empty()
        || key.len() > 256
        || key == "_health"
        || !key
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-_.~".contains(&c))
    {
        return error(StatusCode::BAD_REQUEST, r#"{"error":"invalid key"}"#);
    }
    if owner(key) != store.node {
        return error(StatusCode::CONFLICT, r#"{"error":"wrong shard"}"#);
    }
    match parts.method {
        Method::GET => match store.get(key) {
            Some(value) => reply(StatusCode::OK, value),
            None => error(StatusCode::NOT_FOUND, r#"{"error":"key not found"}"#),
        },
        Method::POST | Method::PUT => {
            let payload = match read_body(body).await {
                Ok(payload) => payload,
                Err(status) => return error(status, r#"{"error":"invalid request body"}"#),
            };
            if payload.iter().find(|b| !b.is_ascii_whitespace()) != Some(&b'{') {
                return error(
                    StatusCode::BAD_REQUEST,
                    r#"{"error":"expected a JSON object with value"}"#,
                );
            }
            match serde_json::from_slice::<SetBody>(&payload) {
                Ok(parsed) => {
                    // RawValue proves the entire body was parsed as valid JSON.
                    let _ = parsed.value;
                    store.set(key, payload);
                    reply(StatusCode::OK, r#"{"ok":true}"#)
                }
                Err(_) => error(
                    StatusCode::BAD_REQUEST,
                    r#"{"error":"expected a JSON object with value"}"#,
                ),
            }
        }
        Method::DELETE => {
            if store.delete(key) {
                reply(StatusCode::OK, r#"{"ok":true}"#)
            } else {
                error(StatusCode::NOT_FOUND, r#"{"error":"key not found"}"#)
            }
        }
        _ => error(
            StatusCode::METHOD_NOT_ALLOWED,
            r#"{"error":"unsupported method"}"#,
        ),
    }
}
