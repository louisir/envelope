using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using Envelope.Windows.Core.Security;
using Envelope.Windows.Services;
using Envelope.Windows.ViewModels;
using Envelope.Windows.Views;

// Disposable single-account lab worker. Only loopback listeners, isolated
// DPAPI stores, fresh identities and an explicitly pinned lab cluster.
internal static partial class Program
{
    static string Read() => Console.ReadLine() ?? throw new EndOfStreamException();
    static void Emit(object data) { Console.WriteLine(JsonSerializer.Serialize(data)); Console.Out.Flush(); }
    static string Hash(string value) => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(value))).ToLowerInvariant();
    static void Check(bool ok, string label) { if (!ok) throw new InvalidDataException(label); }

    [STAThread]
    static int Main()
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        using var deadline = new System.Threading.Timer(_ => Environment.Exit(124), null, 115_000, Timeout.Infinite);
        EnvelopeP2pTransport.LoopbackOnlyForVerification = true;
        try
        {
            var cfg = JsonSerializer.Deserialize<JsonElement>(Read());
            var mode = cfg.GetProperty("mode").GetString();
            if (mode is "groups" or "sync") deadline.Change(1_250_000, Timeout.Infinite);
            if (mode == "render")
            {
                RenderOptions.ProcessRenderMode = RenderMode.SoftwareOnly;
                var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
                app.Startup += async (_, _) => {
                    try { await Run(cfg); app.Shutdown(0); }
                    catch (Exception error) { Error(error); app.Shutdown(1); }
                };
                return app.Run();
            }
            Run(cfg).GetAwaiter().GetResult();
            return 0;
        }
        catch (Exception error) { Error(error); return 1; }
    }

    static void Error(Exception error) => Emit(new { error = error.GetType().Name,
        reason = error is EnvelopeHaServerException e ? e.Code + "/" + e.Reason : null,
        stack = error.StackTrace?.Split('\n').Take(9).Select(s => s.Split(" in ")[0]) });

    static async Task Run(JsonElement cfg)
    {
        string Field(string key) => cfg.GetProperty(key).GetString()!;
        var mode = Field("mode");
        var name = Field("name");
        Check(Guid.TryParseExact(name,"N",out _) && mode is "init" or "send" or "listen" or "resume" or "check" or "render" or "groups" or "sync", "command");
        var root = Path.Combine(AppContext.BaseDirectory, name);
        var provisioning = cfg.TryGetProperty("member", out _);
        bool freshSync = mode=="sync" && cfg.GetProperty("fresh").GetBoolean();
        Check(Directory.Exists(root) == (mode != "init" && !provisioning && !freshSync), "fresh directory");
        var native = new EnvelopeNativeClient(Path.Combine(AppContext.BaseDirectory, "envelope_ffi.dll"));
        var paths = new EnvelopePaths(Path.Combine(root,"profile"), Path.Combine(root,"local"));
        paths.EnsureCreated();
        using var vault = new WindowsSecureStore(Path.Combine(root,"vault"));
        var store = new SecureClientStateStore(vault);
        if (mode == "sync")
        {
            // InitializeAsync loads and validates the durable slot itself.
            // Do not pin a second full startup snapshot throughout the run.
            await DeviceSync(cfg,native,paths,store);
            return;
        }
        var state = await store.LoadAsync();
        if (provisioning)
        {
            Check(state.Identity==null && mode is "listen" or "send","fresh membership");
            state=Member(cfg,native);
            await store.SaveAsync(state);
            Emit(new {empty=true,key=state.Identity!.KeyId,label=state.DeviceId});
        }
        if (mode == "init")
        {
            Check(state.Identity is null && state.Messages.Count == 0 && state.PendingEnvelopes.Count == 0, "initial state");
            var phrase = native.GenerateRecoveryPhrase();
            if (cfg.TryGetProperty("files", out var files) && files.GetBoolean())
                await vault.SaveRecoveryPhraseAsync(phrase);
            var id = native.RecoverIdentity("Net01", phrase);
            state.Identity = SecureIdentityRecord.FromSummary(id);
            state.Settings = state.Settings with { AutoSyncEnabled = false };
            await store.SaveAsync(state);
            Emit(new { contact = native.ContactFromIdentity(id.IdentityJson), id.KeyId, state.DeviceId, empty = true });
            return;
        }
        var me = state.Identity!;
        if (mode=="check" && state.MultiDeviceAccount!=null) {Emit(new {multi=Inspect(state)}); return;}
        if (mode == "check") { Emit(Snapshot(state,native)); return; }
        var diagnostics = new DiagnosticLogService(paths.Logs);
        if (mode == "render")
        {
            Check(!state.Settings.AutoSyncEnabled && state.Settings.SyncServiceUrl is null or "", "offline projection");
            var reader = new EnvelopeClientEngine(native,store,paths,diagnostics,null,null,null);
            await Render(reader,paths,diagnostics,vault,state.Messages.Single());
            return;
        }
        if (state.MultiDeviceAccount!=null)
        {
            await Multiple(cfg,state,native,paths,store,diagnostics);
            return;
        }
        var cluster = Field("cluster");
        Check(cluster.StartsWith("lab-tcp-",StringComparison.Ordinal), "cluster");
        var trust = new HaDeploymentTrust(Field("admin"), ["https://127.0.0.1:1/"], cluster);
        var lab = new LabHttp(cfg);
        using var http = new HttpClient(lab) { Timeout = TimeSpan.FromSeconds(10) };
        if (mode == "groups")
        {
            await RunGroups(cfg, native, paths, diagnostics, store, state, trust, http, root);
            return;
        }
        var watched = new Observed(store);
        if (mode != "resume")
        {
            Check(state.Contacts.Count == 0 && state.PendingEnvelopes.Count == 0 && state.Messages.Count == 0,"unused pair");
            var peer = JsonSerializer.Deserialize<ContactDto>(Field("contact"))!;
            Check(peer.KeyId != me.KeyId,"self");
            state.Contacts.Add(new StoredContact(peer.KeyId, peer.DisplayName, Field("contact"),
                DeviceId:Field("device"), P2pTicket: mode=="send" ? Ticket(cfg,Field("device"),"direct") : null));
            await store.SaveAsync(state);
        }
        else
        {
            var prior = state.PendingEnvelopes.Single();
            Check(prior.DeliveryState == DeliveryState.Pending && prior.EnvelopeBase64.Length > 0 &&
                prior.Ha!.RecipientResultJson == null && prior.EnvelopeId == Field("original"),"pending");
            Emit(new { reopened = Snapshot(state,native) });
        }
        await using var engine = new EnvelopeClientEngine(native, watched, paths, diagnostics, null, trust, http);
        await engine.InitializeAsync();
        if (mode == "listen")
        {
            if (Field("case") != "direct")
            {
                using var directory = new EnvelopeHaServerClient(native,trust,null,null,(_,_,_) => Task.CompletedTask,http);
                var route = Ticket(cfg,state.DeviceId,"route");
                var update = native.CreateDeviceEndpointUpdate(me.IdentityJson, state.DeviceId, route, Guid.NewGuid().ToString("N"));
                var registered = await directory.SendAsync("v2/devices/register","register_route", new {
                    owner_contact = EnvelopeHaProtocol.Element(native.ContactFromIdentity(me.IdentityJson)),
                    endpoint = EnvelopeHaProtocol.Element(update.EndpointJson), expected_version = "0"
                }, me.IdentityJson,me.KeyId,Guid.NewGuid().ToString("N"));
                Check(EnvelopeHaProtocol.Element(registered).GetProperty("status").GetString()=="replicated","route publication");
                Emit(new { registered = Hash(update.EndpointJson) });
            }
            Emit(new { listening = engine.P2pStatus!.Port, empty = engine.State.Messages.Count==0 });
            for (var i=0; i<4; i++)
            {
                var op = Read();
                if (op=="stop") break;
                Check(op=="pull","receiver op");
                var sync = await engine.SynchronizeAutomaticallyAsync();
                Emit(new { sync, after = Snapshot(await store.LoadAsync(),native) });
            }
        }
        else if (mode=="send")
        {
            var text = Field("text");
            Check(text=="D1-"+name,"body");
            await engine.SendTextAsync(state.Contacts.Single().KeyId,text);
        }
        else
        {
            var due = state.PendingEnvelopes.Single().NextAttemptAtUnixMs!.Value;
            var wait = Math.Max(0,due-DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()+100);
            Check(wait<=32000,"retry interval");
            await Task.Delay((int)wait);
            var sync = await engine.SynchronizeAutomaticallyAsync();
            Emit(new { sync });
        }
        Emit(new { end = Snapshot(await store.LoadAsync(),native) });
        if (mode is "send" or "resume" && Read()=="poll")
        {
            var sync = await engine.SynchronizeAutomaticallyAsync();
            Emit(new { sync, final = Snapshot(await store.LoadAsync(),native) });
        }
    }

    static string Ticket(JsonElement cfg,string device,string port)
    {
        int p = cfg.GetProperty(port).GetInt32();
        var host = cfg.GetProperty("host").GetString()!;
        Check(host is "192.168.30.26" or "127.0.0.1" or "192.168.20.60" or "192.168.20.35"
            && p is >=1024 and <=65535,"fixed lab peer");
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        return new EnvelopeP2pTicket(device,[host],p,now,now+600000).Encode();
    }

    static object Snapshot(WindowsClientState state, EnvelopeNativeClient native)
    {
        var peer = state.Contacts.Single();
        var child = state.PendingEnvelopes.SingleOrDefault();
        var item = state.Messages.SingleOrDefault();
        var signature = child?.Ha?.RecipientResultJson;
        var verified = signature != null && new EnvelopeHaProtocol(native).VerifyResult(signature,peer.ContactJson,
            EnvelopeHaProtocol.Binding(child!)).Outcome == "delivered";
        var ack = state.RecipientResultOutbox.SingleOrDefault();
        Check(state.MailboxQuarantine.Count==0 && state.DeferredMailboxEnvelopes.Count==0,"unexpected inbox");
        return new { count=state.Messages.Count, id=item?.EnvelopeId, peer=peer.KeyId, self=state.Identity!.KeyId,
            body=item==null ? null : Hash(item.Text), direction=item?.Direction.ToString(), hidden=item?.IsHidden,
            pending=child?.DeliveryState.ToString(), delivery=child?.Ha?.DeliveryState.ToString(),
            storage=child?.Ha?.StorageState.ToString(), binding=child==null ? null : EnvelopeHaProtocol.Binding(child),
            retained=child?.EnvelopeBase64.Length>0, verified, result=signature, ack=ack?.SignedResultJson,
            ackId=ack?.EnvelopeId, ackHash=ack?.EnvelopeSha256, outcome=ack?.Outcome.ToString() };
    }

    sealed class Observed(SecureClientStateStore inner) : IClientStateStore
    {
        bool planned;
        public Task<WindowsClientState> LoadAsync(CancellationToken token=default) => inner.LoadAsync(token);
        public Task ClearAsync(CancellationToken token=default) => throw new NotSupportedException();
        public async Task SaveAsync(WindowsClientState state,CancellationToken token=default)
        {
            await inner.SaveAsync(state,token);
            if (state.MultiDeviceAccount!=null)
            {
                if (!planned && state.PendingEnvelopes.Count==3 && state.PendingEnvelopes.All(c=>c.EnvelopeBase64.Length>0 &&
                    c.Ha?.StorageState==HaStorageState.LocalPending))
                {
                    planned=true;
                    Emit(new {frozen=state.PendingEnvelopes.Select(EnvelopeHaProtocol.Binding).ToArray(),
                        logical=state.Messages.Single().LogicalMessageId});
                }
                return;
            }
            if (!planned && state.PendingEnvelopes.SingleOrDefault() is { } p && p.EnvelopeBase64.Length>0)
            {
                planned=true;
                Emit(new { staged=EnvelopeHaProtocol.Binding(p), body=Hash(state.Messages.Single().Text),
                    logical=p.LogicalMessageId, beforeNetwork=true });
            }
        }
    }

    sealed class LabHttp : DelegatingHandler
    {
        public Action? BeforePage { get; set; }
        readonly Uri destination;
        readonly bool outage;
        readonly string? primary;
        public LabHttp(JsonElement cfg)
        {
            destination=new Uri(cfg.GetProperty("url").GetString()!);
            var pin=cfg.GetProperty("pin").GetString();
            Check(destination.AbsolutePath=="/" && destination.Port>=1024 &&
                (destination.Scheme=="https" && destination.Host=="192.168.30.26" && pin?.Length==64 ||
                 destination.Scheme=="http" && destination.Host=="127.0.0.1"),"lab destination");
            primary=cfg.TryGetProperty("primary",out var p)?p.GetString():null;
            outage=cfg.GetProperty("mode").GetString()=="send" && cfg.GetProperty("case").GetString()=="recovery";
            InnerHandler=new HttpClientHandler { UseProxy=false, AllowAutoRedirect=false,
                ServerCertificateCustomValidationCallback=(_,cert,_,_)=>cert!=null &&
                    Convert.ToHexString(cert.GetCertHash(HashAlgorithmName.SHA256))==pin };
        }
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken token)
        {
            var uri=request.RequestUri!;
            Check(uri.Host=="127.0.0.1" && uri.Scheme=="https" && uri.Port is 1 or 2 &&
                uri.AbsolutePath.StartsWith("/v2/",StringComparison.Ordinal),"signed endpoint");
            if (uri.Port!=1) throw new HttpRequestException("Only the primary is mapped");
            var path=uri.AbsolutePath;
            string? target=null;
            if (primary!=null && request.Content!=null && path is "/v2/envelopes" or "/v2/routes/lookup")
            {
                using var doc=JsonDocument.Parse(await request.Content.ReadAsStringAsync(token));
                var raw=doc.RootElement.GetProperty("body_b64").GetString()!.Replace('-','+').Replace('_','/');
                using var payload=JsonDocument.Parse(Convert.FromBase64String(raw.PadRight((raw.Length+3)/4*4,'=')));
                var bodyRoot=payload.RootElement;
                target=path=="/v2/envelopes"?bodyRoot.GetProperty("binding").GetProperty("recipient_key_id").GetString()
                    :bodyRoot.GetProperty("owner_key_id").GetString();
            }
            if (outage && path=="/v2/envelopes" && primary==target)
            {
                Emit(new { blocked=path,target });
                throw new HttpRequestException("Lab mailbox unavailable");
            }
            var mapped=new Uri(destination,uri.PathAndQuery);
            Check(mapped.Scheme==destination.Scheme && mapped.Authority==destination.Authority &&
                mapped.PathAndQuery==uri.PathAndQuery,"lab mapping");
            var page = BeforePage != null && path.EndsWith("/pull",StringComparison.Ordinal);
            if (page) BeforePage!();
            HttpResponseMessage response;
            request.RequestUri=mapped;
            try
            {
                response=await base.SendAsync(request,token);
                // The engine checks that a signed roster did not change endpoints.
                // Validate the actual transport first, then undo only our own mapping.
                if (!ReferenceEquals(response.RequestMessage,request) || request.RequestUri!=mapped)
                {
                    response.Dispose();
                    throw new InvalidDataException("Unexpected lab response endpoint");
                }
            }
            finally { request.RequestUri=uri; }
            var body=await response.Content.ReadAsStringAsync(token);
            Emit(new { http=path,target,status=(int)response.StatusCode, sha256=Hash(body) });
            if (page && response.IsSuccessStatusCode)
            {
                using var doc=JsonDocument.Parse(body);
                var root=doc.RootElement;
                Emit(new {page_count=root.GetProperty("items").GetArrayLength(),
                    next_cursor=root.TryGetProperty("next_cursor",out var cursor)?cursor.GetString():null});
            }
            return response;
        }
    }

    static async Task Render(EnvelopeClientEngine reader,EnvelopePaths paths,DiagnosticLogService diagnostics,
                             WindowsSecureStore vault,ChatMessageRecord item)
    {
        var app=Application.Current;
        foreach (var path in new[] {"Themes/Light.xaml","Strings.zh-CN.xaml","Styles.xaml"})
            app.Resources.MergedDictionaries.Add(new ResourceDictionary
                {Source=new Uri("/Envelope.Windows;component/Resources/"+path,UriKind.Relative)});
        app.Resources.Add("BooleanToVisibilityConverter",new BooleanToVisibilityConverter());
        LocalizationService.Current.ApplyCulture("zh-CN");
        ThemeService.Current.ApplyTheme(ThemePreference.Light);
        var guard=new AppPasscodeGuard(new AppPasscodeStore(vault));
        await using var ui=new EnvelopeUiService(reader,paths,diagnostics,new LocalUnlockCoordinator(guard),guard);
        var model=new MainWindowViewModel(ui,LocalizationService.Current,ThemeService.Current);
        var page=new ChatPage {DataContext=model.Chat,Width=1040,Height=760};
        await model.InitializeAsync();
        model.Chat.SelectConversation(item.PeerKeyId);
        await Dispatcher.Yield(DispatcherPriority.Background);
        page.Measure(new Size(1040,760));
        page.Arrange(new Rect(0,0,1040,760));
        page.UpdateLayout();
        var surface=new RenderTargetBitmap(1040,760,96,96,PixelFormats.Pbgra32);
        surface.Render(page);
        var list=(ListBox)page.FindName("MessageList");
        Check(list.Items.Count==1 && list.ItemContainerGenerator.ContainerFromIndex(0) is ListBoxItem,"rendered row");
        static IEnumerable<TextBlock> Texts(DependencyObject obj)
        {
            if(obj is TextBlock t) yield return t;
            for(int i=0;i<VisualTreeHelper.GetChildrenCount(obj);i++)
                foreach(var child in Texts(VisualTreeHelper.GetChild(obj,i))) yield return child;
        }
        var rows=Texts(list).Count(t=>t.Text==item.Text && t.ActualWidth>0 && t.ActualHeight>0 && t.Visibility==Visibility.Visible);
        Emit(new { offscreen=rows, total=list.Items.Count, id=item.EnvelopeId, body=Hash(item.Text) });
        Check(rows==1,"body");
    }
}
