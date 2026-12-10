FROM rust:1.86-bookworm AS build
WORKDIR /app
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN cargo build --release --locked --bin server

FROM debian:bookworm-slim
COPY --from=build /app/target/release/server /usr/local/bin/kv-server
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["kv-server"]
