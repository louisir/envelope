using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text.Json;
using Envelope.Windows.Acceptance;

// Loopback-only, fixed-destination TCP pipes for the acceptance VM.
// No HTTP parsing, TLS termination, credentials, DNS lookup or packet logging.
internal static class Program
{
    private static readonly SemaphoreSlim Capacity = new(32, 32);

    private static int[] PortsForRun(string root)
    {
        var configPath = Path.Combine(root, "..", "state", "config.json");
        // Old standalone two-node runs have no sibling state directory.
        if (!Directory.Exists(Path.GetDirectoryName(configPath))) return [38443, 38444];
        var input = new FileInfo(configPath);
        if (!input.Exists || input.Length > 1024 * 1024 || input.Attributes.HasFlag(FileAttributes.ReparsePoint))
            throw new InvalidDataException("relay_config");
        using var config = JsonDocument.Parse(File.ReadAllBytes(input.FullName));
        return LabRoutes.Parse(config.RootElement.GetProperty("bootstrap_urls")).Select(u => u.Port).Order().ToArray();
    }

    private static async Task<int> Main(string[] args)
    {
        if (args.Length != 1 || !Path.IsPathFullyQualified(args[0])) return 2;
        var root = args[0];
        try
        {
            var address = IPAddress.Parse(Assembly.GetExecutingAssembly().GetCustomAttributes<AssemblyMetadataAttribute>()
                .Single(attribute => attribute.Key == "LabEndpoint").Value!);
            if (address.GetAddressBytes() is not [192, 168, _, > 0 and < 255]) return 3;
            Directory.CreateDirectory(root);
            using var lease = File.Open(Path.Combine(root, "relay.lock"), FileMode.OpenOrCreate, FileAccess.Write, FileShare.None);
            var stop = Path.Combine(root, "stop");
            if (File.Exists(stop)) return 4;
            using var shutdown = new CancellationTokenSource();
            var ports = PortsForRun(root);
            var listeners = new List<TcpListener>();
            try
            {
                foreach (var port in ports)
                {
                    var listener = new TcpListener(IPAddress.Loopback, port) { ExclusiveAddressUse = true };
                    listeners.Add(listener);
                    listener.Start(16);
                }
                var tasks = listeners.Select(listener => AcceptAsync(listener, address, shutdown.Token)).ToArray();
                Ready(root, new { ok = true, pid = Environment.ProcessId, host = address.ToString(), ports });
                while (!File.Exists(stop) && tasks.All(task => !task.IsCompleted)) await Task.Delay(100);
                shutdown.Cancel();
                try { await Task.WhenAll(tasks); }
                catch (OperationCanceledException) { }
                return 0;
            }
            finally
            {
                shutdown.Cancel();
                foreach (var listener in listeners) listener.Dispose();
            }
        }
        catch (Exception error)
        {
            try { Ready(root, new { ok = false, error = error.GetType().Name }); }
            catch { }
            return 1;
        }
    }

    private static void Ready(string root, object result)
    {
        var output = Path.Combine(root, "ready.json");
        File.WriteAllText(output + ".tmp", JsonSerializer.Serialize(result));
        File.Move(output + ".tmp", output, true);
    }

    private static async Task AcceptAsync(TcpListener listener, IPAddress host, CancellationToken token)
    {
        var port = ((IPEndPoint)listener.LocalEndpoint).Port;
        while (!token.IsCancellationRequested)
        {
            var source = await listener.AcceptTcpClientAsync(token);
            if (!Capacity.Wait(0)) { source.Dispose(); continue; }
            _ = ForwardAsync(source, host, port, token);
        }
    }

    private static async Task ForwardAsync(TcpClient source, IPAddress host, int port, CancellationToken token)
    {
        try
        {
            using var client = source;
            using var target = new TcpClient(AddressFamily.InterNetwork) { NoDelay = true };
            client.NoDelay = true;
            using var lifetime = CancellationTokenSource.CreateLinkedTokenSource(token);
            lifetime.CancelAfter(TimeSpan.FromSeconds(5));
            await target.ConnectAsync(host, port, lifetime.Token);
            lifetime.CancelAfter(Timeout.InfiniteTimeSpan);
            using var local = client.GetStream();
            using var remote = target.GetStream();
            var up = local.CopyToAsync(remote, 32 * 1024, lifetime.Token);
            var down = remote.CopyToAsync(local, 32 * 1024, lifetime.Token);
            await Task.WhenAny(up, down);
            lifetime.Cancel();
            await Task.WhenAll(up, down);
        }
        catch (Exception error) when (error is SocketException or IOException or OperationCanceledException or ObjectDisposedException)
        {
            // Close both streams on timeout, disconnect or requested shutdown.
        }
        finally { Capacity.Release(); }
    }
}
