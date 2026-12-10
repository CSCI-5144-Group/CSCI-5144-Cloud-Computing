use hyper::{
    body::to_bytes, client::conn, server::conn::Http, service::service_fn, Body, Request,
    StatusCode,
};
use kv4::{handle, owner, Store};
use std::{convert::Infallible, sync::Arc};

fn runtime() -> tokio::runtime::Runtime {
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(3)
        .enable_all()
        .build()
        .unwrap()
}

async fn ask(store: &Store, method: &str, key: &str, body: &'static str) -> (StatusCode, String) {
    let req = Request::builder()
        .method(method)
        .uri(format!("/{key}"))
        .body(Body::from(body))
        .unwrap();
    let res = handle(store, req).await;
    let status = res.status();
    let body = to_bytes(res.into_body()).await.unwrap();
    (status, String::from_utf8(body.to_vec()).unwrap())
}

#[test]
fn stable_hash_and_balanced_partition() {
    let key = "hello";
    assert_eq!(kv4::hash(key), 0xa430d84680aabd0b);
    let mut counts = [0; 3];
    for i in 0..30000 {
        counts[owner(&format!("key-{i:08}"))] += 1;
    }
    assert!(
        counts.iter().all(|&n| (9800..10200).contains(&n)),
        "{counts:?}"
    );
}

#[test]
fn correct_api_and_independent_shards() {
    runtime().block_on(async {
        let stores = [Store::new(0), Store::new(1), Store::new(2)];
        let key = "example";
        let node = owner(key);
        let s = &stores[node];
        assert_eq!(ask(s, "GET", key, "").await.0, 404);
        assert_eq!(ask(s, "POST", key, r#"{"value":null}"#).await.0, 200);
        assert_eq!(ask(s, "GET", key, "").await.1, r#"{"value":null}"#);
        assert_eq!(
            ask(s, "PUT", key, r#"{"value":{"a":[1,true,"text"]}}"#)
                .await
                .0,
            200
        );
        assert_eq!(
            ask(s, "GET", key, "").await.1,
            r#"{"value":{"a":[1,true,"text"]}}"#
        );
        for invalid in [
            "",
            "{}",
            "[]",
            "[1]",
            r#"{"value":}"#,
            r#"{"value":0,"other":1}"#,
            r#"{"value":1,"value":2}"#,
            r#"{"value":1} trailing"#,
        ] {
            assert_eq!(ask(s, "POST", key, invalid).await.0, 400, "{invalid}");
        }
        assert_eq!(
            ask(s, "GET", key, "").await.1,
            r#"{"value":{"a":[1,true,"text"]}}"#
        );
        assert_eq!(
            ask(&stores[(node + 1) % 3], "POST", key, r#"{"value":42}"#)
                .await
                .0,
            409
        );
        assert_eq!(ask(s, "PATCH", key, "").await.0, 405);
        assert_eq!(ask(s, "GET", "not/a/key", "").await.0, 400);
        assert_eq!(ask(s, "DELETE", key, "").await.0, 200);
        assert_eq!(ask(s, "GET", key, "").await.0, 404);
    });
}

#[test]
fn keepalive_http_roundtrip_on_all_three_nodes() {
    runtime().block_on(async {
        let key_for: [String; 3] = std::array::from_fn(|n| {
            (0..100)
                .map(|i| format!("x{i}"))
                .find(|k| owner(k) == n)
                .unwrap()
        });
        for (node, key) in key_for.into_iter().enumerate() {
            let store = Arc::new(Store::new(node));
            let (client, server) = tokio::io::duplex(65536);
            let service = service_fn(move |req| {
                let store = store.clone();
                async move { Ok::<_, Infallible>(handle(&store, req).await) }
            });
            tokio::spawn(async move {
                Http::new()
                    .http1_only(true)
                    .serve_connection(server, service)
                    .await
                    .unwrap();
            });
            let (mut sender, conn) = conn::handshake(client).await.unwrap();
            tokio::spawn(async move {
                conn.await.unwrap();
            });
            for i in 0..100 {
                let payload = format!(r#"{{"value":{i}}}"#);
                for method in ["POST", "GET"] {
                    std::future::poll_fn(|cx| sender.poll_ready(cx))
                        .await
                        .unwrap();
                    let req = Request::builder()
                        .method(method)
                        .uri(format!("/{key}"))
                        .header("host", "test")
                        .body(if method == "POST" {
                            Body::from(payload.clone())
                        } else {
                            Body::empty()
                        })
                        .unwrap();
                    let res = sender.send_request(req).await.unwrap();
                    assert_eq!(res.status(), 200);
                    let body = to_bytes(res.into_body()).await.unwrap();
                    assert_eq!(
                        body.as_ref(),
                        if method == "POST" {
                            br#"{"ok":true}"#.as_slice()
                        } else {
                            payload.as_bytes()
                        }
                    );
                }
            }
        }
    });
}

#[test]
fn same_key_concurrent_writes_are_atomic() {
    runtime().block_on(async {
        let key = "hot-key";
        let store = Arc::new(Store::new(owner(key)));
        let mut jobs = Vec::new();
        for i in 0..32 {
            let store = store.clone();
            jobs.push(tokio::spawn(async move {
                let payload = format!(r#"{{"value":{i}}}"#);
                let req = Request::builder()
                    .method("POST")
                    .uri(format!("/{key}"))
                    .body(Body::from(payload))
                    .unwrap();
                assert_eq!(handle(&store, req).await.status(), 200);
                let (_, response) = ask(&store, "GET", key, "").await;
                let value = serde_json::from_str::<serde_json::Value>(&response).unwrap()["value"]
                    .as_u64()
                    .unwrap();
                assert!(value < 32);
            }));
        }
        for job in jobs {
            job.await.unwrap();
        }
    });
}
