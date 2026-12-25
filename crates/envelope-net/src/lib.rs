use iroh::{Endpoint, EndpointAddr, RelayMode, endpoint::presets};
use iroh_tickets::endpoint::EndpointTicket;
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream, ToSocketAddrs};
use std::sync::OnceLock;
use std::time::{Duration, Instant};
use thiserror::Error;

pub const NET_PROTOCOL_VERSION: u16 = 1;
pub const STATUS_OK: &str = "ok";
pub const STATUS_ERROR: &str = "error";
pub const MAX_FRAME_BYTES: usize = 8 * 1024 * 1024;
pub const ENVELOPE_IROH_ALPN: &[u8] = b"envelope/opaque-envelope/1";
const IROH_ONLINE_TIMEOUT: Duration = Duration::from_secs(10);
const IO_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeliveryAck {
    pub version: u16,
    pub status: String,
    pub envelope_id: String,
    pub detail: String,
}

#[derive(Debug, Clone)]
pub struct P2pEndpointInfo {
    pub endpoint_id: String,
    pub ticket: String,
    pub direct_addrs: Vec<String>,
    pub relay_urls: Vec<String>,
    pub online: bool,
}

#[derive(Debug, Error)]
pub enum NetError {
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
    #[error("json error: {0}")]
    Json(#[from] serde_json::Error),
    #[error("frame is too large: {0} bytes")]
    FrameTooLarge(usize),
    #[error("envelope frame is empty")]
    EmptyFrame,
    #[error("unsupported ack version {0}")]
    UnsupportedAckVersion(u16),
    #[error("delivery rejected: {0}")]
    DeliveryRejected(String),
    #[error("p2p error: {0}")]
    P2p(String),
    #[error("invalid p2p endpoint ticket: {0}")]
    InvalidP2pTicket(String),
}

pub type Result<T> = std::result::Result<T, NetError>;

impl DeliveryAck {
    pub fn ok(envelope_id: impl Into<String>, detail: impl Into<String>) -> Self {
        Self {
            version: NET_PROTOCOL_VERSION,
            status: STATUS_OK.to_string(),
            envelope_id: envelope_id.into(),
            detail: detail.into(),
        }
    }

    pub fn error(envelope_id: impl Into<String>, detail: impl Into<String>) -> Self {
        Self {
            version: NET_PROTOCOL_VERSION,
            status: STATUS_ERROR.to_string(),
            envelope_id: envelope_id.into(),
            detail: detail.into(),
        }
    }

    pub fn is_ok(&self) -> bool {
        self.version == NET_PROTOCOL_VERSION
            && self.status == STATUS_OK
            && !self.envelope_id.trim().is_empty()
    }

    pub fn verify_delivery(&self, expected_id: &str) -> Result<()> {
        validate_ack(self)?;
        if !self.is_ok() {
            return Err(NetError::DeliveryRejected(self.detail.clone()));
        }
        if expected_id.is_empty() || self.envelope_id != expected_id {
            return Err(NetError::DeliveryRejected(
                "ack envelope ID mismatch".into(),
            ));
        }
        Ok(())
    }
}

fn validate_frame_size(size: usize) -> Result<()> {
    match size {
        0 => Err(NetError::EmptyFrame),
        1..=MAX_FRAME_BYTES => Ok(()),
        _ => Err(NetError::FrameTooLarge(size)),
    }
}

fn connect(addr: impl ToSocketAddrs) -> std::io::Result<TcpStream> {
    let addresses = addr.to_socket_addrs()?;
    let start = Instant::now();
    let mut last = None;
    for address in addresses {
        let remaining = IO_TIMEOUT.saturating_sub(start.elapsed());
        if remaining.is_zero() {
            return Err(std::io::ErrorKind::TimedOut.into());
        }
        match TcpStream::connect_timeout(&address, remaining) {
            Ok(stream) => return Ok(stream),
            Err(error) => last = Some(error),
        }
    }
    Err(last.unwrap_or_else(|| std::io::ErrorKind::InvalidInput.into()))
}

// Socket timeouts apply to one read/write. Bound a whole frame so partial
// transfers cannot keep the single-threaded listener busy indefinitely.
struct TcpFrame<'a> {
    stream: &'a mut TcpStream,
    deadline: Instant,
}

impl<'a> TcpFrame<'a> {
    fn new(stream: &'a mut TcpStream) -> Self {
        Self {
            stream,
            deadline: Instant::now() + IO_TIMEOUT,
        }
    }

    fn remaining(&self) -> std::io::Result<Duration> {
        let duration = self.deadline.saturating_duration_since(Instant::now());
        if duration.is_zero() {
            return Err(std::io::ErrorKind::TimedOut.into());
        }
        Ok(duration)
    }
}

impl Read for TcpFrame<'_> {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        self.stream.set_read_timeout(Some(self.remaining()?))?;
        self.stream.read(buf)
    }
}

impl Write for TcpFrame<'_> {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        self.stream.set_write_timeout(Some(self.remaining()?))?;
        self.stream.write(buf)
    }

    fn flush(&mut self) -> std::io::Result<()> {
        self.stream.flush()
    }
}

/// The envelope ID is encrypted. Call `verify_delivery` with the sender's
/// original ID before treating the transport response as confirmation.
pub fn send_envelope<A: ToSocketAddrs>(addr: A, envelope: &[u8]) -> Result<DeliveryAck> {
    validate_frame_size(envelope.len())?;
    let mut stream = connect(addr)?;
    write_envelope_frame(&mut TcpFrame::new(&mut stream), envelope)?;
    let ack = read_ack(&mut TcpFrame::new(&mut stream))?;
    if !ack.is_ok() {
        return Err(NetError::DeliveryRejected(ack.detail));
    }
    Ok(ack)
}

pub fn serve<A, F>(addr: A, mut handler: F) -> Result<()>
where
    A: ToSocketAddrs,
    F: FnMut(Vec<u8>) -> DeliveryAck,
{
    let listener = TcpListener::bind(addr)?;
    for stream in listener.incoming() {
        let mut stream = match stream {
            Err(error)
                if matches!(
                    error.kind(),
                    std::io::ErrorKind::Interrupted
                        | std::io::ErrorKind::ConnectionAborted
                        | std::io::ErrorKind::ConnectionReset
                ) =>
            {
                continue;
            }
            other => other?,
        };
        let ack = match read_envelope_frame(&mut TcpFrame::new(&mut stream)) {
            Ok(envelope) => handler(envelope),
            Err(error) => DeliveryAck::error("", error.to_string()),
        };
        let _ = write_ack(&mut TcpFrame::new(&mut stream), &ack);
    }
    Ok(())
}

pub fn p2p_serve_blocking<F, R>(on_ready: R, handler: F) -> Result<()>
where
    F: FnMut(Vec<u8>) -> DeliveryAck,
    R: FnOnce(P2pEndpointInfo),
{
    runtime()?.block_on(p2p_serve(on_ready, handler))
}

pub fn p2p_send_envelope_blocking(ticket: &str, envelope: &[u8]) -> Result<DeliveryAck> {
    runtime()?.block_on(p2p_send_envelope(ticket, envelope))
}

pub async fn p2p_serve<F, R>(on_ready: R, mut handler: F) -> Result<()>
where
    F: FnMut(Vec<u8>) -> DeliveryAck,
    R: FnOnce(P2pEndpointInfo),
{
    let endpoint = build_p2p_endpoint(true).await?;
    let online = wait_until_online(&endpoint).await;
    on_ready(p2p_endpoint_info(&endpoint, online));

    while let Some(incoming) = endpoint.accept().await {
        let accepting = match incoming.accept() {
            Ok(accepting) => accepting,
            Err(_) => continue,
        };
        let conn = match tokio::time::timeout(IO_TIMEOUT, accepting).await {
            Ok(Ok(conn)) => conn,
            _ => continue,
        };

        let (mut send, mut recv) = match tokio::time::timeout(IO_TIMEOUT, conn.accept_bi()).await {
            Ok(Ok(streams)) => streams,
            _ => continue,
        };

        let ack = match tokio::time::timeout(IO_TIMEOUT, recv.read_to_end(MAX_FRAME_BYTES)).await {
            Ok(Ok(payload)) => match validate_frame_size(payload.len()) {
                Err(error) => DeliveryAck::error("", error.to_string()),
                Ok(()) => handler(payload),
            },
            Ok(Err(error)) => DeliveryAck::error("", error.to_string()),
            Err(_) => continue,
        };

        if let Ok(payload) = write_json_payload(&ack) {
            let _ = tokio::time::timeout(IO_TIMEOUT, send.write_all(&payload)).await;
            let _ = send.finish();
            let _ = tokio::time::timeout(Duration::from_secs(3), conn.closed()).await;
        }
    }

    Ok(())
}

pub async fn p2p_send_envelope(ticket: &str, envelope: &[u8]) -> Result<DeliveryAck> {
    validate_frame_size(envelope.len())?;
    let ticket = ticket
        .parse::<EndpointTicket>()
        .map_err(|error| NetError::InvalidP2pTicket(error.to_string()))?;
    let endpoint = build_p2p_endpoint(false).await?;
    let _ = wait_until_online(&endpoint).await;
    let result = tokio::time::timeout(IO_TIMEOUT, exchange(&endpoint, ticket, envelope)).await;
    endpoint.close().await;
    result.map_err(to_p2p_error)?
}

async fn exchange(
    endpoint: &Endpoint,
    ticket: EndpointTicket,
    envelope: &[u8],
) -> Result<DeliveryAck> {
    let addr = EndpointAddr::from(ticket);
    let conn = endpoint
        .connect(addr, ENVELOPE_IROH_ALPN)
        .await
        .map_err(to_p2p_error)?;

    let (mut send, mut recv) = conn.open_bi().await.map_err(to_p2p_error)?;
    send.write_all(envelope).await.map_err(to_p2p_error)?;
    send.finish().map_err(to_p2p_error)?;

    let ack_payload = recv
        .read_to_end(MAX_FRAME_BYTES)
        .await
        .map_err(to_p2p_error)?;
    let ack = read_json_payload::<DeliveryAck>(&ack_payload)?;
    validate_ack(&ack)?;
    if !ack.is_ok() {
        return Err(NetError::DeliveryRejected(ack.detail));
    }

    conn.close(0u8.into(), b"done");
    Ok(ack)
}

pub fn write_envelope_frame<W: Write>(writer: &mut W, envelope: &[u8]) -> Result<()> {
    validate_frame_size(envelope.len())?;
    writer.write_all(&(envelope.len() as u32).to_be_bytes())?;
    writer.write_all(envelope)?;
    writer.flush()?;
    Ok(())
}

pub fn read_envelope_frame<R: Read>(reader: &mut R) -> Result<Vec<u8>> {
    let mut length_bytes = [0u8; 4];
    reader.read_exact(&mut length_bytes)?;
    let length = u32::from_be_bytes(length_bytes) as usize;
    validate_frame_size(length)?;

    let mut payload = vec![0u8; length];
    reader.read_exact(&mut payload)?;
    Ok(payload)
}

pub fn write_ack<W: Write>(writer: &mut W, ack: &DeliveryAck) -> Result<()> {
    write_json_frame(writer, ack)
}

pub fn read_ack<R: Read>(reader: &mut R) -> Result<DeliveryAck> {
    let ack = read_json_frame(reader)?;
    validate_ack(&ack)?;
    Ok(ack)
}

fn validate_ack(ack: &DeliveryAck) -> Result<()> {
    if ack.version != NET_PROTOCOL_VERSION {
        return Err(NetError::UnsupportedAckVersion(ack.version));
    }
    if ack.status != STATUS_ERROR && !ack.is_ok() {
        return Err(NetError::DeliveryRejected(
            "invalid acknowledgement status or missing envelope ID".into(),
        ));
    }
    Ok(())
}

fn write_json_frame<W, T>(writer: &mut W, value: &T) -> Result<()>
where
    W: Write,
    T: Serialize,
{
    let payload = serde_json::to_vec(value)?;
    if payload.len() > MAX_FRAME_BYTES {
        return Err(NetError::FrameTooLarge(payload.len()));
    }
    writer.write_all(&(payload.len() as u32).to_be_bytes())?;
    writer.write_all(&payload)?;
    writer.flush()?;
    Ok(())
}

fn read_json_frame<R, T>(reader: &mut R) -> Result<T>
where
    R: Read,
    T: DeserializeOwned,
{
    let mut length_bytes = [0u8; 4];
    reader.read_exact(&mut length_bytes)?;
    let length = u32::from_be_bytes(length_bytes) as usize;
    if length > MAX_FRAME_BYTES {
        return Err(NetError::FrameTooLarge(length));
    }

    let mut payload = vec![0u8; length];
    reader.read_exact(&mut payload)?;
    Ok(serde_json::from_slice(&payload)?)
}

async fn build_p2p_endpoint(accept_incoming: bool) -> Result<Endpoint> {
    let mut builder = Endpoint::builder(presets::N0).relay_mode(RelayMode::Default);
    if accept_incoming {
        builder = builder.alpns(vec![ENVELOPE_IROH_ALPN.to_vec()]);
    }
    builder.bind().await.map_err(to_p2p_error)
}

async fn wait_until_online(endpoint: &Endpoint) -> bool {
    tokio::time::timeout(IROH_ONLINE_TIMEOUT, endpoint.online())
        .await
        .is_ok()
}

fn p2p_endpoint_info(endpoint: &Endpoint, online: bool) -> P2pEndpointInfo {
    let addr = endpoint.addr();
    let ticket = EndpointTicket::new(addr.clone()).to_string();
    P2pEndpointInfo {
        endpoint_id: endpoint.id().to_string(),
        ticket,
        direct_addrs: addr.ip_addrs().map(|addr| addr.to_string()).collect(),
        relay_urls: addr.relay_urls().map(|url| url.to_string()).collect(),
        online,
    }
}

fn write_json_payload<T>(value: &T) -> Result<Vec<u8>>
where
    T: Serialize,
{
    let payload = serde_json::to_vec(value)?;
    if payload.len() > MAX_FRAME_BYTES {
        return Err(NetError::FrameTooLarge(payload.len()));
    }
    Ok(payload)
}

fn read_json_payload<T>(payload: &[u8]) -> Result<T>
where
    T: DeserializeOwned,
{
    if payload.len() > MAX_FRAME_BYTES {
        return Err(NetError::FrameTooLarge(payload.len()));
    }
    Ok(serde_json::from_slice(payload)?)
}

fn runtime() -> Result<&'static tokio::runtime::Runtime> {
    if tokio::runtime::Handle::try_current().is_ok() {
        return Err(NetError::P2p(
            "blocking P2P operation inside a Tokio runtime; use the async API".into(),
        ));
    }
    static RUNTIME: OnceLock<std::result::Result<tokio::runtime::Runtime, String>> =
        OnceLock::new();
    match RUNTIME.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread()
            .enable_all()
            .build()
            .map_err(|error| error.to_string())
    }) {
        Ok(runtime) => Ok(runtime),
        Err(error) => Err(NetError::P2p(format!(
            "tokio runtime initialization failed: {error}"
        ))),
    }
}

fn to_p2p_error(error: impl std::fmt::Display) -> NetError {
    NetError::P2p(error.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use envelope_core::Identity;
    use std::io::Cursor;

    #[test]
    fn acknowledgements_must_match_the_sent_envelope() {
        let ack = DeliveryAck::ok("expected", "imported");
        assert!(ack.verify_delivery("expected").is_ok());
        assert!(ack.verify_delivery("different").is_err());
        assert!(DeliveryAck::ok("", "").verify_delivery("").is_err());
        assert!(
            DeliveryAck::error("expected", "failed")
                .verify_delivery("expected")
                .is_err()
        );
    }

    #[test]
    fn tcp_frame_deadline_covers_partial_transfers() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = connect(listener.local_addr().unwrap()).unwrap();
        let (mut server, _) = listener.accept().unwrap();
        write_envelope_frame(&mut TcpFrame::new(&mut client), b"frame").unwrap();
        let mut frame = TcpFrame::new(&mut server);
        let mut length = [0; 4];
        frame.read_exact(&mut length).unwrap();
        assert_eq!(u32::from_be_bytes(length), 5);
        frame.deadline = Instant::now();
        assert_eq!(
            frame.read(&mut [0; 5]).unwrap_err().kind(),
            std::io::ErrorKind::TimedOut
        );
        assert_eq!(
            frame.write(b"late").unwrap_err().kind(),
            std::io::ErrorKind::TimedOut
        );
        let mut payload = [0; 5];
        TcpFrame::new(&mut server).read_exact(&mut payload).unwrap();
        assert_eq!(&payload, b"frame");
    }

    #[test]
    fn malformed_frames_and_success_acks_are_rejected() {
        for ack in [
            DeliveryAck::ok("  ", "missing ID"),
            DeliveryAck {
                version: NET_PROTOCOL_VERSION + 1,
                ..DeliveryAck::ok("id", "unsupported")
            },
            DeliveryAck {
                status: "pending".into(),
                ..DeliveryAck::ok("id", "unknown")
            },
        ] {
            let mut bytes = Vec::new();
            write_ack(&mut bytes, &ack).unwrap();
            assert!(!ack.is_ok());
            assert!(read_ack(&mut Cursor::new(bytes)).is_err());
        }
        let mut bytes = Vec::new();
        assert!(matches!(
            write_envelope_frame(&mut bytes, &[]),
            Err(NetError::EmptyFrame)
        ));
        assert!(bytes.is_empty());
        assert!(matches!(
            read_envelope_frame(&mut Cursor::new([0; 4])),
            Err(NetError::EmptyFrame)
        ));
        assert!(matches!(
            read_envelope_frame(&mut Cursor::new([0, 0, 0, 3, 1, 2])),
            Err(NetError::Io(_))
        ));
        assert!(matches!(
            p2p_send_envelope_blocking("", &[]),
            Err(NetError::EmptyFrame)
        ));
    }

    #[tokio::test]
    async fn nested_blocking_calls_return_errors_without_panics() {
        assert!(matches!(
            p2p_send_envelope_blocking("", b"bad"),
            Err(NetError::P2p(_))
        ));
    }

    #[test]
    fn invalid_p2p_inputs_fail_before_endpoint_creation() {
        assert!(matches!(
            p2p_send_envelope_blocking("", b"bad"),
            Err(NetError::InvalidP2pTicket(_))
        ));
        assert!(matches!(
            p2p_send_envelope_blocking("", &vec![0; MAX_FRAME_BYTES + 1]),
            Err(NetError::FrameTooLarge(_))
        ));
    }

    #[test]
    fn envelope_frame_round_trip() {
        let alice = Identity::generate("Alice");
        let bob = Identity::generate("Bob");
        let envelope = envelope_core::encrypt_opaque_text(&alice, &bob.contact(), "hello", 1)
            .unwrap()
            .envelope_bytes;

        let mut bytes = Vec::new();
        write_envelope_frame(&mut bytes, &envelope).unwrap();
        let decoded = read_envelope_frame(&mut Cursor::new(bytes)).unwrap();

        assert_eq!(decoded, envelope);
    }

    #[test]
    fn oversize_frame_is_rejected_before_allocation() {
        let length = ((MAX_FRAME_BYTES + 1) as u32).to_be_bytes();
        let error = read_envelope_frame(&mut Cursor::new(length)).unwrap_err();

        assert!(matches!(error, NetError::FrameTooLarge(size) if size == MAX_FRAME_BYTES + 1));
    }

    #[test]
    fn blocking_runtime_is_reused() {
        let first = runtime().unwrap() as *const tokio::runtime::Runtime;
        let second = runtime().unwrap() as *const tokio::runtime::Runtime;

        assert_eq!(first, second);
    }
}
