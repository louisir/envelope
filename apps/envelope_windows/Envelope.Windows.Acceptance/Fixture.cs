using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;

namespace Envelope.Windows.Acceptance;

// Only included in this separate, unpublished test executable. The transport
// checks every endpoint, including newly discovered signed business nodes.
internal sealed class LoopbackOnly(HashSet<Uri> origins, HttpMessageHandler handler) : DelegatingHandler(handler)
{
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
    {
        var uri = request.RequestUri ?? throw new InvalidDataException();
        if (!origins.Contains(new Uri(uri.GetLeftPart(UriPartial.Authority))) || uri.UserInfo.Length != 0)
            throw new InvalidDataException("non_lab_endpoint");
        return base.SendAsync(request, token);
    }
}

// The dedicated lab relay cuts only this process's path. Keep the request
// authority, pinned TLS validation and HTTP transport configuration intact.
internal static class LocalN3
{
    internal static Func<SocketsHttpConnectionContext, CancellationToken, ValueTask<Stream>>? Callback(
        string? option, HashSet<Uri> origins)
    {
        if (option is null) return null;
        if (option != "1" || origins.Count < 2 || !origins.All(LabRoutes.IsOrigin))
            throw new InvalidDataException("local_n3_configuration");
        return ConnectAsync;
    }

    internal static IPEndPoint Endpoint(DnsEndPoint destination, Uri? request)
    {
        if (request is not { IsAbsoluteUri: true } || request.Scheme != Uri.UriSchemeHttps ||
            request.UserInfo.Length != 0 || request.Host != "127.0.0.1" ||
            destination.Host != request.Host || destination.Port != request.Port ||
            destination.AddressFamily is not (AddressFamily.Unspecified or AddressFamily.InterNetwork))
            throw new InvalidDataException("local_n3_endpoint");
        return new IPEndPoint(IPAddress.Loopback, LabRoutes.OutagePort(destination.Port));
    }

    private static async ValueTask<Stream> ConnectAsync(SocketsHttpConnectionContext context, CancellationToken token)
    {
        var target = Endpoint(context.DnsEndPoint, context.InitialRequestMessage.RequestUri);
        token.ThrowIfCancellationRequested();
        var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
        try
        {
            socket.NoDelay = true;
            await socket.ConnectAsync(target, token).ConfigureAwait(false);
            token.ThrowIfCancellationRequested();
            return new NetworkStream(socket, ownsSocket: true);
        }
        catch
        {
            socket.Dispose();
            throw;
        }
    }
}

internal sealed record Fixture(HaDeploymentTrust Trust, byte[] Pin, WindowsClientState Initial)
{
    public string DeviceKey => Initial.Identity!.KeyId;
    public string AccountKey => Initial.MultiDeviceAccount!.AccountKeyId;
    public string PeerKey => Initial.Contacts.Single().KeyId;

    public HttpClient Connect(out bool localN3)
    {
        var origins = Trust.BootstrapUrls.Select(url => new Uri(url)).ToHashSet();
        var callback = LocalN3.Callback(Environment.GetEnvironmentVariable("ENVELOPE_LAB_LOCAL_N3"), origins);
        var transport = new SocketsHttpHandler
        {
            UseProxy = false,
            AllowAutoRedirect = false,
            UseCookies = false,
            ConnectTimeout = TimeSpan.FromSeconds(3),
            SslOptions = new()
            {
                RemoteCertificateValidationCallback = (_, cert, _, _) => cert is not null &&
                    CryptographicOperations.FixedTimeEquals(Pin, cert.GetCertHash(HashAlgorithmName.SHA256))
            },
        };
        if (callback is not null) transport.ConnectCallback = callback;
        localN3 = transport.ConnectCallback is not null;
        return new HttpClient(new LoopbackOnly(origins, transport))
            { Timeout = Timeout.InfiniteTimeSpan };
    }

    public static Fixture Load(string root, EnvelopeNativeClient native)
    {
        var config = Program.Read(Path.Combine(root, "config.json"));
        var data = Program.Read(Path.Combine(root, "fixture.json"));
        var now = Program.Now;
        var pin = Convert.FromHexString(config.GetProperty("tls_sha256").GetString()!);
        var urls = config.GetProperty("bootstrap_urls").EnumerateArray().Select(v => v.GetString()!).ToArray();
        var admin = config.GetProperty("admin_public").GetString()!;
        var cluster = config.GetProperty("cluster_id").GetString()!;
        var actual = LabRoutes.Parse(data.GetProperty("bootstrap_urls"));
        if (pin.Length != 32 || string.IsNullOrWhiteSpace(cluster) || string.IsNullOrWhiteSpace(admin) ||
            cluster != data.GetProperty("cluster_id").GetString() || admin != data.GetProperty("admin_public").GetString() ||
            !actual.SetEquals(LabRoutes.Parse(config.GetProperty("bootstrap_urls"))))
            throw new InvalidDataException("fixture_trust");

        var rootContact = data.GetProperty("root_contact");
        var peerContact = data.GetProperty("peer_contact");
        var owner = native.ParseContact(rootContact.GetRawText());
        var peer = native.ParseContact(peerContact.GetRawText());
        var device = data.GetProperty("device_identity").GetRawText();
        var deviceContact = native.ParseContact(native.ContactFromIdentity(device));
        var cert = data.GetProperty("certificate");
        var roster = data.GetProperty("roster");
        var peerRoster = data.GetProperty("peer_roster");
        void Check(object command) => native.MultiDevice(JsonSerializer.Serialize(command));
        Check(new { op = "verify_certificate", certificate = cert, expected_root_contact = rootContact, now_unix_ms = now });
        Check(new { op = "verify_roster", roster, expected_root_contact = rootContact, min_roster_version = 1, now_unix_ms = now });
        Check(new { op = "verify_roster", roster = peerRoster, expected_root_contact = peerContact, min_roster_version = 1, now_unix_ms = now });
        var certificate = JsonNode.Parse(cert.GetRawText());
        if (owner.KeyId == peer.KeyId || cert.GetProperty("device_contact").GetProperty("key_id").GetString() != deviceContact.KeyId ||
            !roster.GetProperty("devices").EnumerateArray().Any(item => JsonNode.DeepEquals(JsonNode.Parse(item.GetRawText()), certificate)))
            throw new InvalidDataException("fixture_member");
        var account = new MultiDeviceAccountState
        {
            AccountContactJson = owner.ContactJson, AccountKeyId = owner.KeyId, AccountDisplayName = owner.DisplayName,
            OwnRosterJson = roster.GetRawText(), OwnRosterObjectVersion = "1", RosterPublished = true,
        };
        account.RosterVersions[owner.KeyId] = roster.GetProperty("roster_version").GetUInt64();
        account.RosterVersions[peer.KeyId] = peerRoster.GetProperty("roster_version").GetUInt64();
        account.PeerRosters[peer.KeyId] = peerRoster.GetRawText();
        var state = new WindowsClientState
        {
            DeviceId = cert.GetProperty("device_id").GetString()!,
            Identity = new(device, deviceContact.KeyId, owner.DisplayName, now),
            MultiDeviceAccount = account,
            Settings = new(AutoBackupIntervalHours: 0),
            Contacts = [StoredContact.FromSummary(peer)],
        };
        state.Validate();
        return new(new(admin, urls, cluster), pin, state);
    }

    public async Task InstallAsync(IClientStateStore store)
    {
        var existing = await store.LoadAsync();
        if (existing.Identity is null)
        {
            if (existing.Messages.Count != 0 || existing.PendingEnvelopes.Count != 0 || existing.Contacts.Count != 0)
                throw new InvalidDataException("nonempty_fixture");
            await store.SaveAsync(Initial);
            return;
        }
        // A restart may only reuse this exact test identity. Never replace an
        // existing state or reset the durable send counter.
        if (existing.Identity.KeyId != DeviceKey || existing.DeviceId != Initial.DeviceId ||
            existing.MultiDeviceAccount is not { RootIdentityJson: null } account || account.AccountKeyId != AccountKey ||
            existing.Settings.LocalLockEnabled || !existing.Settings.AutoSyncEnabled ||
            existing.Contacts.Count != 1 || existing.Contacts.Single().KeyId != PeerKey ||
            existing.HaClusterWatermarks.Any(m => m.ClusterId != Trust.ClusterId))
            throw new InvalidDataException("fixture_mismatch");
    }
}
