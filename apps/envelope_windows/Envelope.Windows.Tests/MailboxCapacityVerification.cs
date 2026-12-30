using System.Reflection;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Tests;

// Host-only test. Synthetic UTF-8 queue bodies are never transmitted as messages.
internal static class MailboxCapacityVerification
{
    private const int MiB = 1024 * 1024;

    private static void Check(bool ok, string label)
    {
        if (!ok) throw new InvalidOperationException(label);
    }

    public static async Task RunAsync()
    {
        var root = Directory.CreateTempSubdirectory("Envelope-Mailbox-");
        try
        {
            await VerifyAsync(root.FullName);
        }
        finally
        {
            // DirectoryInfo is the fresh, private directory created by this test.
            root.Delete(recursive: true);
        }
    }

    private static async Task VerifyAsync(string root)
    {
        var paths = new EnvelopePaths(Path.Combine(root,"profile"),Path.Combine(root,"local"));
        paths.EnsureCreated();
        var method = typeof(EnvelopeClientEngine).GetMethod("StageDeferredMailboxEnvelopeCore",
            BindingFlags.Instance | BindingFlags.NonPublic)!;
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var stamp = 0;
        bool Stage(EnvelopeClientEngine engine, string id, int bytes) =>
            (bool)method.Invoke(engine, [id, "sender", new string('A',bytes),
                ("missing_prerequisite","waiting"), now + ++stamp, null])!;

        async Task Step(Action<EnvelopeClientEngine> test)
        {
            using var vault = new WindowsSecureStore(Path.Combine(root,"vault"));
            var store = new SecureClientStateStore(vault);
            await using var engine = new EnvelopeClientEngine(new EnvelopeNativeClient(), store, paths,
                new DiagnosticLogService(paths.Logs));
            await engine.InitializeAsync();
            test(engine);
            Check(engine.State.Messages.Count==0 && engine.State.RecipientResultOutbox.Count==0, "unexpected message or signature");
            await store.SaveAsync(engine.State);
        }

        await Step(engine =>
        {
            for (var i=0; i<1001; i++)
                engine.State.MailboxQuarantine.Add(new MailboxQuarantineRecord(
                    $"q{i}","sender","invalid_payload","metadata","00",4,now-2000+i));
            for (var i=0; i<257; i++) Check(Stage(engine,$"e{i}",4), "admission");
        });
        await Step(engine =>
        {
            var q = engine.State.MailboxQuarantine;
            var pending = engine.State.DeferredMailboxEnvelopes;
            Check(q.Count==1000 && q.All(x=>x.EnvelopeId is not ("q0" or "q1")) &&
                q.Single(x=>x.EnvelopeId=="e0").ReasonCode=="deferred_capacity_evicted" &&
                pending.Count==256 && pending.All(x=>x.EnvelopeId!="e0"),"durable count limits");
            pending.Clear();
            Check(!Stage(engine,"too-large",12*MiB+1) &&
                q.Single(x=>x.EnvelopeId=="too-large").ReasonCode=="deferred_payload_too_large","single limit");
            Check(Stage(engine,"under",12*MiB-1), "under");
        });
        await Step(engine =>
        {
            var pending=engine.State.DeferredMailboxEnvelopes;
            Check(pending.Single().EnvelopeBase64.Length==12*MiB-1, "under-limit body");
            pending.Clear();
            for (var i=0; i<5; i++) Check(Stage(engine,$"body{i}",12*MiB), "full item");
            Check(Stage(engine,"tail",4*MiB-1) && pending.Sum(x=>x.EnvelopeSizeBytes)==64*MiB-1, "total minus one");
            Check(Stage(engine,"edge",1), "exact limit");
        });
        await Step(engine =>
        {
            Check(engine.State.DeferredMailboxEnvelopes.Sum(x=>x.EnvelopeBase64.Length)==64*MiB, "reopen at limit");
            Check(Stage(engine,"cross",1), "cross");
        });
        await Step(engine =>
        {
            var pending = engine.State.DeferredMailboxEnvelopes;
            Check(pending.Sum(x=>x.EnvelopeBase64.Length)==52*MiB+1 && pending.All(x=>x.EnvelopeId!="body0") &&
                engine.State.MailboxQuarantine.Single(x=>x.EnvelopeId=="body0").ReasonCode=="deferred_capacity_evicted",
                "oldest evicted");
            Check(Stage(engine,"continue",4),"resume");
        });
        await Step(engine => Check(engine.State.DeferredMailboxEnvelopes.Sum(x=>x.EnvelopeBase64.Length)==52*MiB+5,
            "resumed write survived restart"));
        Console.WriteLine("[PASS] Vault reopen after count and byte limits, eviction, and resumed write");
    }
}
