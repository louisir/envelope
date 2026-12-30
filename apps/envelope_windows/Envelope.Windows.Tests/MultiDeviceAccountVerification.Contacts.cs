using System.Security.Cryptography;
using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;

namespace Envelope.Windows.Tests;

internal static partial class MultiDeviceAccountVerification
{
    private static async Task VerifyContactRecoveryAsync(EnvelopeNativeClient native, EnvelopeClientEngine source,
        Store baseline, EnvelopeClientEngine peer, EnvelopeClientEngine second, Relay relay, string root)
    {
        var contact = Element(peer.ExportOwnContactJson());
        var peerId = peer.State.MultiDeviceAccount!.AccountKeyId;
        var secondId = second.State.MultiDeviceAccount!.AccountKeyId;
        var authors = new[] { source.State.DeviceId, baseline.Read().DeviceId }.Order(StringComparer.Ordinal).ToArray();
        Require(authors[0] != authors[1], "need distinct authors");
        object Entry(int revision, int author, string remark, bool deleted = false) =>
            new { contact, remark, deleted, revision, author_device_id = authors[author] };
        var high = Entry(200, 1, "winner");
        var low = Entry(200, 0, "loser");
        var tombstone = Entry(201, 0, "removed", true);
        var other = new { contact = Element(second.ExportOwnContactJson()), remark = "other", revision = 209, author_device_id = authors[0] };
        foreach (var winnerFirst in new[] { true, false })
        {
            var store = new Store();
            await store.SaveAsync(baseline.Read());
            var paths = new EnvelopePaths(Path.Combine(root, $"order-{winnerFirst}", "profile"),
                Path.Combine(root, $"order-{winnerFirst}", "local"));
            EnvelopeClientEngine Open() => new(native, store, paths, new DiagnosticLogService(paths.Logs))
            {
                DeviceRosterLookupForVerification = relay.Lookup,
                DeviceRosterPublishForVerification = relay.Publish
            };
            ulong counter = 2400;
            Task Receive(EnvelopeClientEngine target, params object[] entries)
            {
                var envelope = Seal(native, source, target, $"batch-{winnerFirst}-{++counter}", "contact_sync",
                    new { contacts = entries }, counter);
                return target.ImportEnvelopeAsync(envelope.GetProperty("envelope_b64").GetString()!, source.State.Identity!.KeyId);
            }
            await using (var engine = Open())
            {
                await engine.InitializeAsync();
                await Receive(engine, winnerFirst ? high : low);
                await Receive(engine, winnerFirst ? low : high);
                var stamp = engine.State.MultiDeviceAccount!.ContactStamps[peerId];
                Require(stamp.Revision == 200 && stamp.AuthorDeviceId == authors[1] &&
                    engine.State.Contacts.Single().Remark == "winner", "ordinal tie-break in either order");
                await Receive(engine, tombstone);
            }
            await using (var engine = Open())
            {
                await engine.InitializeAsync();
                await Receive(engine, high);
                Require(engine.State.Contacts.Count == 0 && engine.State.MultiDeviceAccount!.ContactTombstones.ContainsKey(peerId),
                    "stale snapshot cannot revive a contact after restart");
                await MustThrow<CryptographicException>(() => Receive(engine, other, Entry(201, 0, "conflict")));
                foreach (var snapshot in new[] { engine.State, store.Read() })
                    Require(snapshot.Contacts.Count == 0 && !snapshot.MultiDeviceAccount!.ContactStamps.ContainsKey(secondId)
                        && snapshot.MultiDeviceAccount.ContactTombstones.ContainsKey(peerId) && snapshot.MultiDeviceAccount.ContactClock == 201,
                        "a conflicting final entry rolls back the whole batch and clock");
                await Receive(engine, other, Entry(202, 0, "restored"));
            }
            await using (var engine = Open())
            {
                await engine.InitializeAsync();
                await Receive(engine, tombstone, low);
                Require(engine.State.Contacts.Single(c => c.KeyId == peerId).Remark == "restored" &&
                    engine.State.Contacts.Single(c => c.KeyId == secondId).Remark == "other" &&
                    !engine.State.MultiDeviceAccount!.ContactTombstones.ContainsKey(peerId), "later batch survives reopen and stale replay");
            }
        }
        Console.WriteLine("[PASS] Contact merge in both orders, full batch rollback, tombstone and re-add after reopen");
    }
}
