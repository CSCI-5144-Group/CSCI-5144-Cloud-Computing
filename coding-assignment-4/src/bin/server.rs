use hyper::{server::conn::Http, service::service_fn};
use kv4::{handle, Store, NODES};
use std::{convert::Infallible, net::SocketAddr, sync::Arc};
use tokio::net::TcpListener;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() != 4 {
        return Err("usage: server NODE_ID BIND_ADDRESS RUNTIME_THREADS".into());
    }
    let node: usize = args[1].parse()?;
    let addr: SocketAddr = args[2].parse()?;
    let threads: usize = args[3].parse()?;
    if node >= NODES || threads == 0 || threads > 256 {
        return Err("NODE_ID must be 0..2; RUNTIME_THREADS must be 1..256".into());
    }
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(threads)
        .enable_all()
        .build()?
        .block_on(async move {
            let listener = TcpListener::bind(addr).await?;
            let store = Arc::new(Store::new(node));
            eprintln!("node {node} listening on {addr} with {threads} runtime threads");
            loop {
                match listener.accept().await {
                    Ok((socket, _)) => {
                        if socket.set_nodelay(true).is_err() {
                            continue;
                        }
                        let store = Arc::clone(&store);
                        tokio::spawn(async move {
                            let service = service_fn(move |request| {
                                let store = Arc::clone(&store);
                                async move { Ok::<_, Infallible>(handle(&store, request).await) }
                            });
                            if let Err(e) = Http::new()
                                .http1_only(true)
                                .http1_keep_alive(true)
                                .serve_connection(socket, service)
                                .await
                            {
                                if !e.is_incomplete_message() && !e.is_closed() {
                                    eprintln!("connection: {e}");
                                }
                            }
                        });
                    }
                    Err(e) => {
                        eprintln!("accept: {e}");
                        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
                    }
                }
            }
        })
}
