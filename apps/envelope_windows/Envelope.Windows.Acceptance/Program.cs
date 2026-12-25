using System.Diagnostics;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using Envelope.Windows.Core.Security;
using Envelope.Windows.Services;

namespace Envelope.Windows.Acceptance;

internal static partial class Program
{
    private static string _root = "";
    private static string _stage = "startup";
    private static string? _sendError;
    private sealed class ReceiptCleanup : IDisposable
    {
        public ChatProbe? Probe { get; set; }
        public void Dispose() => Probe?.FlushReceipts();
    }
    internal static string SessionId { get; } = Guid.NewGuid().ToString("N");
    internal static long Now => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
    private static readonly Stopwatch SessionClock = Stopwatch.StartNew();
    internal readonly record struct Stamp(long WallMs, long MonoMs);
    internal static Stamp SampleTime() => new(Now, SessionClock.ElapsedMilliseconds);

    // The same process clock is sampled at delivery events and file probes.
    // A new process always starts a new epoch, even with the same profile.
    private static void OutputClock(string id)
    {
        var time = SampleTime();
        Output(id, new { ok = true, id, now_ms = time.WallMs, pid = Environment.ProcessId, session_id = SessionId,
            mono_session = SessionId, mono_ms = time.MonoMs, surface = "wpf_offscreen" });
    }

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length != 1 || !Path.IsPathFullyQualified(args[0])) return 2;
        try
        {
            _root = Path.GetFullPath(args[0]);
            using var lease = File.Open(Path.Combine(_root, "session.lock"), FileMode.OpenOrCreate, FileAccess.Write, FileShare.None);
            Directory.CreateDirectory(Path.Combine(_root, "in"));
            Directory.CreateDirectory(Path.Combine(_root, "out"));
            RenderOptions.ProcessRenderMode = RenderMode.SoftwareOnly;
            var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            app.DispatcherUnhandledException += (_, e) =>
            {
                e.Handled = true;
                Failure(e.Exception);
                app.Shutdown(1);
            };
            app.Startup += async (_, _) =>
            {
                try { await RunAsync(app); app.Shutdown(0); }
                catch (Exception error) { Failure(error); app.Shutdown(1); }
            };
            return app.Run();
        }
        catch { return 2; }
    }

    private static string ErrorClass(Exception error) => error is EnvelopeHaServerException ha
        ? $"HA_{(int)ha.StatusCode}" : error.GetBaseException().GetType().Name;

    private static void Failure(Exception error)
    {
        try { Output(_stage == "commands" ? "fatal" : "ready", new { ok = false, stage = _stage, error = ErrorClass(error) }); }
        catch { /* Never prompt on an unattended test machine. */ }
    }

    internal static JsonElement Read(string path)
    {
        if (new FileInfo(path).Length > 1024 * 1024) throw new InvalidDataException();
        return EnvelopeHaProtocol.Element(File.ReadAllText(path));
    }

    internal static void Event(object entry) =>
        File.AppendAllText(Path.Combine(_root, "events.jsonl"), JsonSerializer.Serialize(entry) + "\n");

    private static void Output(string id, object value)
    {
        var path = Path.Combine(_root, "out", id + ".json");
        var temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        File.WriteAllText(temp, JsonSerializer.Serialize(value));
        File.Move(temp, path, overwrite: true);
    }

    // A crash between saving a sent message and writing out/<id>.json must
    // never cause the command to run twice. Unfinished claims require audit.
    private static bool ClaimSend(string id)
    {
        var directory = Directory.CreateDirectory(Path.Combine(_root, "claims"));
        var path = Path.Combine(directory.FullName, id + ".send");
        try
        {
            using var claim = File.Open(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            claim.Write(System.Text.Encoding.ASCII.GetBytes(SessionId));
            claim.Flush(flushToDisk: true);
            return true;
        }
        catch (IOException) when (File.Exists(path)) { return false; }
    }

    private static async Task RunAsync(Application app)
    {
        _stage = "resources";
        foreach (var path in new[] { "Themes/Light.xaml", "Strings.zh-CN.xaml", "Styles.xaml" })
            app.Resources.MergedDictionaries.Add(new ResourceDictionary
                { Source = new Uri($"/Envelope.Windows;component/Resources/{path}", UriKind.Relative) });
        app.Resources.Add("BooleanToVisibilityConverter", new BooleanToVisibilityConverter());
        LocalizationService.Current.ApplyCulture("zh-CN");
        ThemeService.Current.ApplyTheme(ThemePreference.Light);

        _stage = "fixture";
        var native = new EnvelopeNativeClient(Path.Combine(AppContext.BaseDirectory, "envelope_ffi.dll"));
#if VERIFY_OFFSCREEN
        await VerifyOffscreenAsync(native);
#else
        var fixture = Fixture.Load(_root, native);
        using var http = fixture.Connect(out var localN3);
        var paths = new EnvelopePaths(Path.Combine(_root, "profile"), Path.Combine(_root, "local"));
        paths.EnsureCreated();
        _stage = "encrypted_store";
        using var vault = new WindowsSecureStore(Path.Combine(paths.PrivateRoot, "Windows", "SecureStore"));
        var store = new SecureClientStateStore(vault);
        await fixture.InstallAsync(store);
        await using var timing = new LabTimingLog(_root);
        vault.SaveTimingForVerification = timing.RecordSave;
        var records = new Observation(store, timing);
        var diagnostics = new DiagnosticLogService(paths.Logs);
        var engine = new EnvelopeClientEngine(native, records, paths, diagnostics, null, fixture.Trust, http)
            { TimingForVerification = timing.Record };
        engine.DeviceSendPhaseForVerification = records.RecordPhase;
        engine.ReadSyncForVerification = read => File.AppendAllText(
            Path.Combine(_root, "read-sync.jsonl"), JsonSerializer.Serialize(read) + "\n");
        var guard = new AppPasscodeGuard(new AppPasscodeStore(vault));
        // Dispose after the automation loop has stopped and no further signed
        // receipts can land. An absent ACK remains null at that point.
        using var receipts = new ReceiptCleanup();
        await using var workspace = new EnvelopeUiService(engine, paths, diagnostics, new LocalUnlockCoordinator(guard), guard,
            error => _sendError = ErrorClass(error));
        _stage = "engine";
        await engine.InitializeAsync();
        _stage = "startup_sync";
        await engine.SynchronizeAsync();
        _stage = "chat";
        var probe = new ChatProbe(workspace, records, fixture.PeerKey);
        receipts.Probe = probe;
        await probe.InitializeAsync();
        Output("ready", new { ok = true, now_ms = Now, pid = Environment.ProcessId, session_id = SessionId, mono_session = SessionId, account_key_id = fixture.AccountKey,
            device_key_id = fixture.DeviceKey, peer_key_id = fixture.PeerKey, surface = "wpf_offscreen", local_n3 = localN3 });
        _stage = "commands";
        var completed = new HashSet<string>(Directory.EnumerateFiles(Path.Combine(_root, "out"), "*.json")
            .Select(path => Path.GetFileNameWithoutExtension(path)), StringComparer.OrdinalIgnoreCase);
        var inbox = Path.Combine(_root, "in");
        var archive = Directory.CreateDirectory(Path.Combine(_root, "completed")).FullName;
        void Archive(string path, string id)
        {
            if (!File.Exists(Path.Combine(_root, "out", id + ".json"))) return;
            try { File.Move(path, Path.Combine(archive, id + ".json")); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
        }
        while (true)
        {
            probe.PublishAcknowledged();
            foreach (var path in Directory.EnumerateFiles(inbox, "*.json").OrderBy(p => p, StringComparer.Ordinal))
            {
                var id = Path.GetFileNameWithoutExtension(path);
                if (id.Length is 0 or > 128 || !id.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_' or '.')) continue;
                if (!completed.Add(id)) { Archive(path, id); continue; }
                try
                {
                    JsonElement command;
                    try { command = Read(path); }
                    catch (Exception error) when (error is IOException or JsonException)
                    {
                        await Task.Delay(100);
                        command = Read(path);
                    }
                    if (command.GetProperty("id").ToString() != id) throw new InvalidDataException();
                    switch (command.GetProperty("op").GetString())
                    {
                        case "send":
                            _sendError = null;
                            if (!ClaimSend(id))
                            {
                                Output(id, new { ok = false, id, session_id = SessionId, error = "incomplete_previous_send" });
                                break;
                            }
                            var response = await probe.SendAsync(id, command.GetProperty("text").GetString()!,
                                command.GetProperty("recipient_key_id").GetString()!);
                            Output(id, response);
                            break;
                        case "inspect":
                            Output(id, await records.InspectAsync(id, vault));
                            break;
                        case "ping":
                            Output(id, new { ok = true, id, now_ms = Now, pid = Environment.ProcessId, session_id = SessionId });
                            break;
                        case "clock":
                            OutputClock(id);
                            break;
                        case "stop":
                            Output(id, new { ok = true, id, now_ms = Now });
                            return;
                        default: throw new InvalidDataException();
                    }
                }
                catch (Exception error) { Output(id, new { ok = false, id, error = _sendError ?? ErrorClass(error) }); }
                finally { Archive(path, id); }
            }
            await Task.Delay(20);
        }
#endif
    }
}
