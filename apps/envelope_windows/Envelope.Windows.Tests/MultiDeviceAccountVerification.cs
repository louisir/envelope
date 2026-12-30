using System.Net;
using System.Reflection;
using System.Text.Json;
using System.Text.Json.Nodes;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;

namespace Envelope.Windows.Tests;

internal static partial class MultiDeviceAccountVerification
{
    public static async Task RunAsync(bool keepScratch = false, bool routesOnly = false)
    {
        var native = new EnvelopeNativeClient();
        var root = Path.GetFullPath(Path.Combine(Path.GetTempPath(), "Envelope.Windows.MultiDeviceVerification", Guid.NewGuid().ToString("N")));
        var relay = new Relay(native);
        var engines = new List<EnvelopeClientEngine>();
        var stores = new Dictionary<EnvelopeClientEngine, Store>();
        async Task<EnvelopeClientEngine> NewEngine(string name, Store? existingStore = null)
        {
            var paths = new EnvelopePaths(Path.Combine(root, name, "profile"), Path.Combine(root, name, "local"));
            var store = existingStore ?? new Store();
            var engine = new EnvelopeClientEngine(native, store, paths, new DiagnosticLogService(paths.Logs));
            engine.DeviceRosterLookupForVerification = relay.Lookup;
            engine.DeviceRosterPublishForVerification = relay.Publish;
            engine.DeviceEnvelopeDeliveryForVerification = (pending, token) =>
            {
                var durable = store.Read();
                var batch = durable.PendingEnvelopes.Where(item => item.LogicalMessageId == pending.LogicalMessageId).ToArray();
                Require(batch.Length == pending.ChildCount && batch.Any(item => item.EnvelopeId == pending.EnvelopeId && item.EnvelopeBase64 == pending.EnvelopeBase64),
                    "entire fanout batch is durable before any transport side effect");
                relay.Messages.Add(pending);
                return Task.FromResult(new DeliveryResult("verification-relay", DeliveryState.Pending, "accepted by test transport; no synthetic delivery evidence"));
            };
            engines.Add(engine); stores[engine] = store;
            await engine.InitializeAsync();
            return engine;
        }
        async Task Link(EnvelopeClientEngine primary, EnvelopeClientEngine secondary)
        {
            var request = await secondary.CreateDeviceLinkRequestAsync();
            var challenge = Element(request).GetProperty("challenge").GetString()!;
            var completion = await primary.ApproveDeviceLinkAsync(request, challenge);
            var alternate = await NewEngine("pending-" + Guid.NewGuid().ToString("N"));
            var alternateRequest = await alternate.CreateDeviceLinkRequestAsync();
            var alternateChallenge = Element(alternateRequest).GetProperty("challenge").GetString()!;
            var pending = alternate.State.PendingDeviceLink;
            Require(pending is not null && alternateRequest != request, "independent pending request");
            await MustThrow<System.Security.Cryptography.CryptographicException>(
                () => alternate.CompleteDeviceLinkAsync(completion));
            Require(!alternate.HasIdentity && alternate.State.PendingDeviceLink == pending &&
                    alternate.State.Contacts.Count == 0 && alternate.State.Messages.Count == 0,
                "unrelated completion leaves pending request and directory intact");
            var incomplete = JsonNode.Parse(completion)!.AsObject();
            incomplete.Remove("contacts_envelope_b64");
            await MustThrow<InvalidDataException>(() => secondary.CompleteDeviceLinkAsync(incomplete.ToJsonString()));
            var wrongRequest = JsonNode.Parse(completion)!.AsObject();
            wrongRequest["pairing_request"]!["generation"] = 2;
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => secondary.CompleteDeviceLinkAsync(wrongRequest.ToJsonString()));
            Require(!secondary.HasIdentity && secondary.State.PendingDeviceLink is not null,
                "incomplete snapshot and mismatched pairing request leave device unbound");
            await secondary.CompleteDeviceLinkAsync(completion);
            Require(secondary.State.MultiDeviceAccount!.RootIdentityJson is null, "linked device has no root secret");
            var roster = secondary.State.MultiDeviceAccount.OwnRosterJson;
            await MustThrow<InvalidOperationException>(() =>
                secondary.ApproveDeviceLinkAsync(alternateRequest, alternateChallenge));
            await MustThrow<InvalidOperationException>(() => secondary.RevokeAccountDeviceAsync(primary.State.DeviceId));
            Require(secondary.State.MultiDeviceAccount.OwnRosterJson == roster &&
                    primary.State.MultiDeviceAccount!.OwnRosterJson == roster,
                "linked management refusals preserve both rosters");
            Require(secondary.State.Identity!.KeyId != primary.State.Identity!.KeyId, "independent device signing identities");
            Require(secondary.State.MultiDeviceAccount.AccountKeyId == primary.State.MultiDeviceAccount!.AccountKeyId, "same visible root account");
            Require(secondary.State.RecipientResultOutbox.Count == 0, "binding snapshot does not invent a relay receipt");
        }
        async Task VerifyRetryFixture()
        {
            var retrySource = await NewEngine("retry-source");
            var retryOwner = await NewEngine("retry-owner");
            var retired = await NewEngine("retry-retired");
            await retrySource.CreateMultiDeviceAccountAsync("Retry source");
            await retryOwner.CreateMultiDeviceAccountAsync("Retry owner");
            await Link(retryOwner, retired);
            await retrySource.ImportContactAsync(retryOwner.ExportOwnContactJson());
            await retryOwner.ImportContactAsync(retrySource.ExportOwnContactJson());
            var retryMessage = await retrySource.SendTextAsync(retryOwner.State.MultiDeviceAccount!.AccountKeyId, "retry check");
            await retryOwner.RevokeAccountDeviceAsync(retired.State.DeviceId);
            await Link(retryOwner, await NewEngine("retry-replacement"));
            await VerifyRetryRosterAsync(native, stores[retrySource], relay, root, retryMessage.LogicalMessageId!,
                retryOwner.State.Identity!.KeyId, retired.State.Identity!.KeyId, retryOwner);
        }
        try
        {
            if (routesOnly)
            {
                await VerifyRetryFixture();
                return;
            }
            var alice1 = await NewEngine("alice-primary");
            var aliceCreated = await alice1.CreateMultiDeviceAccountAsync("Alice");
            await MustThrow<NotSupportedException>(() => alice1.CreateIdentityAsync("legacy"));
            var emptyArchive = await alice1.ExportLocalBackupAsync();
            using (var archive = JsonDocument.Parse(await File.ReadAllBytesAsync(emptyArchive)))
                Require(archive.RootElement.GetProperty("kind").GetString() == "device-history-v1",
                    "a bound account exports its encrypted history");
            var originalSettings = alice1.State.Settings;
            var scheduled = originalSettings with
            {
                AutoBackupIntervalHours = 1,
                AutoBackupRetentionCount = 1,
                AutoBackupLastAtUnixMs = null
            };
            await alice1.UpdateSettingsAsync(scheduled with { AutoBackupIntervalHours = 0 });
            Require(await alice1.RunDueAccountBackupAsync() is null, "disabled auto backup");
            await alice1.UpdateSettingsAsync(scheduled);
            var concurrent = await Task.WhenAll(alice1.RunDueAccountBackupAsync(), alice1.RunDueAccountBackupAsync());
            var automatic = concurrent.Single(p => p != null)!;
            Require(File.Exists(automatic) && alice1.State.Settings.AutoBackupLastAtUnixMs > 0,
                "only one automatic archive per interval");
            var folder = Path.GetDirectoryName(automatic)!;
            var unrelated = Path.Combine(folder, $"account-auto-unrelated-{Guid.NewGuid():N}.json");
            File.WriteAllText(unrelated, "{}");
            await alice1.UpdateSettingsAsync(scheduled);
            stores[alice1].FailWhen = state => state.Settings.AutoBackupLastAtUnixMs.HasValue;
            try { await MustThrow<IOException>(() => alice1.RunDueAccountBackupAsync()); }
            finally { stores[alice1].FailWhen = null; }
            Require(File.Exists(automatic) && alice1.State.Settings.AutoBackupLastAtUnixMs == null &&
                stores[alice1].Read().Settings.AutoBackupLastAtUnixMs == null,
                "failed save keeps last known archive and leaves schedule due");
            var rotated = await alice1.RunDueAccountBackupAsync();
            Require(File.Exists(rotated) && !File.Exists(automatic) && File.Exists(emptyArchive) && File.Exists(unrelated),
                "rotate only this device's automatic archives");
            await alice1.UpdateSettingsAsync(originalSettings);
            await MustThrow<EnvelopeNativeException>(() => alice1.SealGroupTextAsync("grp-old", "legacy"));
            var bob1 = await NewEngine("bob-primary");
            await bob1.CreateMultiDeviceAccountAsync("Bob");
            var legacyIntro = native.CreateIntroBundle(bob1.State.Identity!.IdentityJson, bob1.State.DeviceId, "ticket", 600);
            await MustThrow<NotSupportedException>(() => alice1.ImportContactAsync(legacyIntro.BundleJson));
            var invalidCard = JsonNode.Parse(bob1.ExportOwnContactJson())!.AsObject();
            invalidCard["agreement_public"] = "invalid";
            await MustThrow<EnvelopeNativeException>(() => alice1.ImportContactAsync(invalidCard.ToJsonString()));
            Require(alice1.State.Contacts.Count == 0, "a legacy device invitation cannot become a root account contact or a P2P retry route");
            await alice1.ImportContactAsync(bob1.ExportOwnContactJson(), "Bob remark");
            await bob1.ImportContactAsync(alice1.ExportOwnContactJson());
            var alice2 = await NewEngine("alice-linked");
            await Link(alice1, alice2);
            Require(alice2.State.Contacts.Single().Remark == "Bob remark", "encrypted initial contact snapshot imports account metadata");
            var bob2 = await NewEngine("bob-linked");
            await Link(bob1, bob2);

            // No primary-device method is invoked here: a linked Windows device
            // seals with only its own private identity and publicly signed rosters.
            var sent = await alice2.SendTextAsync(bob1.State.MultiDeviceAccount!.AccountKeyId, "phone is off");
            var savesAfterSend = stores[alice2].Saves;
            var checkedRosters = new List<string>();
            alice2.DeviceRosterLookupForVerification = (key, byDevice, token) =>
            {
                checkedRosters.Add(key);
                return relay.Lookup(key, byDevice, token);
            };
            foreach (var owner in new[] { aliceCreated.Identity.KeyId, bob1.State.MultiDeviceAccount.AccountKeyId })
                await InvokeAsync<JsonElement>(alice2, "LookupMultiDeviceRosterCoreAsync", owner, CancellationToken.None, false);
            alice2.DeviceRosterLookupForVerification = relay.Lookup;
            Require(checkedRosters.Count == 2 && stores[alice2].Saves == savesAfterSend,
                "unchanged own and peer rosters are freshly checked without rewriting encrypted client state");
            var targets = relay.Messages.Where(item => item.LogicalMessageId == sent.LogicalMessageId).ToArray();
            Require(targets.Length == 3 && targets.Select(item => item.RecipientKeyId).Distinct().Count() == 3,
                "two peer devices and own sibling each have separate ciphertext/mailbox bindings");
            Require(targets.Select(item => item.EnvelopeId).Distinct().Count() == 3, "transport envelopes are unique");
            Require(targets.All(item => item.Ha!.SenderKeyId == alice2.State.Identity!.KeyId), "daily HA actor is the independent device");
            VerifyMultiDeviceDeliveryStates(alice2, sent);
            var bobEnvelope = targets.Single(item => item.RecipientKeyId == bob1.State.Identity!.KeyId);
            var bobImported = await bob1.ImportEnvelopeAsync(bobEnvelope.EnvelopeBase64, alice2.State.Identity!.KeyId);
            Require(bobImported.Message.Direction == MessageDirection.Incoming && bobImported.Message.ConversationId == aliceCreated.Identity.KeyId,
                "inbound device identity maps to the root-account conversation");
            var mirror = targets.Single(item => item.RecipientKeyId == alice1.State.Identity!.KeyId);
            var mirrored = await alice1.ImportEnvelopeAsync(mirror.EnvelopeBase64, alice2.State.Identity.KeyId);
            Require(mirrored.Message.Direction == MessageDirection.Outgoing && mirrored.Message.LogicalMessageId == sent.LogicalMessageId,
                "own-device mirror remains one outgoing logical message");
            var duplicate = await bob1.ImportEnvelopeAsync(bobEnvelope.EnvelopeBase64, alice2.State.Identity.KeyId);
            Require(duplicate.Duplicate && bob1.State.Messages.Count(item => item.Text == "phone is off") == 1,
                "repeated transport delivery does not duplicate business messages");
            VerifyHaCatchUp(stores[bob1].Read(), bobEnvelope);
            await VerifySendPriorityAsync(native, stores[bob1], bobEnvelope, relay, root);
            await VerifyReadyStoreRepliesAsync(native, stores[bob1], relay, root);
            var signedResult = await InvokeAsync<string?>(bob1, "SignRecipientResultCoreAsync", bobEnvelope.EnvelopeId, CancellationToken.None, alice2.State.Identity.KeyId);
            await VerifyBatchInboxAsync(native, alice2, bob1, stores[bob1], relay, root, alice1);
            await VerifyDeferredDeviceEnvelopeAsync(native, alice2, bob1);
            await VerifyContactRollbackAsync(alice2, stores[alice2], bob1);

            var bobDeviceContact = native.ContactFromIdentity(bob1.State.Identity!.IdentityJson);
            await VerifyDeferredAfterExpiryAsync(native, alice2, bob1, bobEnvelope, bobDeviceContact);
            await InvokeAsync<bool>(alice2, "ApplyRecipientResultCoreAsync", bobEnvelope.EnvelopeId, signedResult!, bobDeviceContact, CancellationToken.None);
            Require(alice2.State.Messages.Single(item => item.LogicalMessageId == sent.LogicalMessageId).DeliveryState == DeliveryState.Delivered,
                "one peer's signed durable result establishes Delivered while siblings still await their own copies");

            var deliveriesBefore = relay.Messages.Count;
            stores[alice2].FailWhen = state => state.Messages.Any(item => item.Text == "must not escape");
            await MustThrow<IOException>(() => alice2.SendTextAsync(bob1.State.MultiDeviceAccount.AccountKeyId, "must not escape"));
            stores[alice2].FailWhen = null;
            Require(relay.Messages.Count == deliveriesBefore && !alice2.State.Messages.Any(item => item.Text == "must not escape"),
                "failed durable outbox transaction has no transport side effect");

            var rollbackEnvelope = Seal(native, alice2, bob1, "rollback-message", "chat_text", new { text = "rollback-inbound", peer_account_contact = Element(bob1.ExportOwnContactJson()) }, 900);
            stores[bob1].FailWhen = state => state.Messages.Any(item => item.Text == "rollback-inbound");
            await MustThrow<IOException>(() => bob1.ImportEnvelopeAsync(rollbackEnvelope.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId));
            stores[bob1].FailWhen = null;
            Require(!bob1.State.Messages.Any(item => item.Text == "rollback-inbound") &&
                !bob1.State.MultiDeviceAccount!.AppliedEvents.ContainsKey(aliceCreated.Identity.KeyId + ":rollback-message"), "failed inbound save rolls back message and logical dedup state");
            await bob1.ImportEnvelopeAsync(rollbackEnvelope.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId);
            bob1.DeviceRosterLookupForVerification = (_, _, _) => throw new EnvelopeHaServerException("BUSY", HttpStatusCode.ServiceUnavailable);
            await MustThrow<EnvelopeHaServerException>(() => bob1.ImportEnvelopeAsync(rollbackEnvelope.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId));
            bob1.DeviceRosterLookupForVerification = (_, _, _) => throw new JsonException("truncated directory response");
            await MustThrow<HttpRequestException>(() => bob1.ImportEnvelopeAsync(rollbackEnvelope.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId));
            bob1.DeviceRosterLookupForVerification = relay.Lookup;
            Require(!PermanentPoison(new EnvelopeHaServerException("BUSY", HttpStatusCode.ServiceUnavailable)) &&
                !PermanentPoison(new HttpRequestException("directory", new JsonException())) &&
                !PermanentPoison(new IOException("transient local storage")), "network and local storage failures never become permanent poison");
            bob1.DeviceRosterLookupForVerification = (_, _, _) => throw new EnvelopeHaServerException("AUTH_FAILED", HttpStatusCode.Forbidden, reason: "UNKNOWN_DEVICE");
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => bob1.ImportEnvelopeAsync(rollbackEnvelope.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId));
            bob1.DeviceRosterLookupForVerification = relay.Lookup;

            var wrongBindingEnvelope = Seal(native, alice2, bob1, "outer-mismatch", "chat_text", new { text = "must not apply wrong binding", peer_account_contact = Element(bob1.ExportOwnContactJson()) }, 901);
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => InvokeAsync<EnvelopeImportResult>(bob1,
                "ImportEnvelopeAndPersistCoreAsync", wrongBindingEnvelope.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId, CancellationToken.None, "wrong-outer-id", null));
            Require(!bob1.State.Messages.Any(item => item.Text == "must not apply wrong binding") &&
                !bob1.State.RecipientResultOutbox.Any(item => item.EnvelopeId == wrongBindingEnvelope.GetProperty("envelope_id").GetString()),
                "valid signed ciphertext with wrong outer binding has no business effect or inner Delivered receipt");

            // Same wire ID from another account remains a different logical message.
            var bobToAlice = Seal(native, bob1, alice1, "shared-id", "chat_text", new { text = "Bob scoped ID", peer_account_contact = Element(alice1.ExportOwnContactJson()) }, 910);
            await alice1.ImportEnvelopeAsync(bobToAlice.GetProperty("envelope_b64").GetString()!, bob1.State.Identity.KeyId);
            var ownMirror = Seal(native, alice2, alice1, "shared-id", "chat_text", new { text = "Alice scoped ID", peer_account_contact = Element(bob1.ExportOwnContactJson()) }, 911, bob1.State.MultiDeviceAccount.AccountKeyId);
            await alice1.ImportEnvelopeAsync(ownMirror.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId);
            Require(alice1.State.Messages.Count(item => item.LogicalMessageId?.EndsWith(":shared-id") == true) == 2,
                "different account senders may reuse a wire logical ID without message loss");
            var conflict = Seal(native, alice2, alice1, "shared-id", "chat_text", new { text = "conflicting same sender", peer_account_contact = Element(bob1.ExportOwnContactJson()) }, 912, bob1.State.MultiDeviceAccount.AccountKeyId);
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => alice1.ImportEnvelopeAsync(conflict.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId));

            var extra = await NewEngine("contact-isolation");
            await extra.CreateMultiDeviceAccountAsync("Separate contact");
            await VerifyContactRecoveryAsync(native, alice1, stores[alice2], bob1, extra, relay, root);
            var contact = Element(bob1.ExportOwnContactJson());
            var high = Seal(native, alice1, alice2, "contact-high", "contact_sync", new { contacts = new[] { new { contact, remark = "new revision", revision = 100, author_device_id = alice1.State.DeviceId } } }, 920);
            var low = Seal(native, alice1, alice2, "contact-low", "contact_sync", new { contacts = new[] { new { contact, remark = "old snapshot", revision = 99, author_device_id = alice1.State.DeviceId } } }, 921);
            await alice2.ImportEnvelopeAsync(high.GetProperty("envelope_b64").GetString()!, alice1.State.Identity!.KeyId);
            await alice2.ImportEnvelopeAsync(low.GetProperty("envelope_b64").GetString()!, alice1.State.Identity!.KeyId);
            Require(alice2.State.Contacts.Single().Remark == "new revision", "late snapshot cannot replace newer Lamport revision");
            var sameStampConflict = Seal(native, alice1, alice2, "contact-conflict", "contact_sync", new { contacts = new[] { new { contact, remark = "different content", revision = 100, author_device_id = alice1.State.DeviceId } } }, 922);
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => alice2.ImportEnvelopeAsync(sameStampConflict.GetProperty("envelope_b64").GetString()!, alice1.State.Identity.KeyId));
            Require(alice2.State.Contacts.Single().Remark == "new revision", "same-stamp conflicting contact update rolls back");
            await alice2.UpdateContactRemarkAsync(bob1.State.MultiDeviceAccount.AccountKeyId, "local edit after observation");
            Require(alice2.State.MultiDeviceAccount!.ContactStamps[bob1.State.MultiDeviceAccount.AccountKeyId].Revision == 101,
                "local edit advances observed Lamport clock independently of wall time");
            var invalidAuthor = Seal(native, alice1, alice2, "contact-invalid-author", "contact_sync", new { contacts = new[] { new { contact,
                remark = "unauthorized author", revision = 102, author_device_id = "not-authorized" } } }, 923);
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => alice2.ImportEnvelopeAsync(invalidAuthor.GetProperty("envelope_b64").GetString()!, alice1.State.Identity.KeyId));
            Require(alice2.State.Contacts.Single().Remark == "local edit after observation", "contact author must belong to the root-signed device history");

            var priorDeliveries = relay.Messages.Count;
            var delayedMirror = Seal(native, alice2, alice1, "delayed-mirror-before-delete", "chat_text", new { text = "delayed before contact deletion",
                peer_account_contact = contact }, 927, recipientAccountOverride: bob1.State.MultiDeviceAccount.AccountKeyId);
            await alice2.DeleteContactAsync(bob1.State.MultiDeviceAccount.AccountKeyId);
            Require(relay.Messages.Count == priorDeliveries && alice2.State.Contacts.Count == 0 && alice2.State.MultiDeviceAccount.ContactTombstones.Count == 1,
                "contact deletion creates a same-account tombstone without sending a legacy control packet");
            var deletedPayload = ((JsonElement)Invoke(alice2, "ContactSyncEventCore")!).GetProperty("payload");
            var deletedSnapshot = Seal(native, alice2, alice1, "contact-deleted", "contact_sync", deletedPayload, 924);
            await alice1.ImportEnvelopeAsync(deletedSnapshot.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId);
            Require(alice1.State.Contacts.Count == 0 && alice1.State.MultiDeviceAccount!.ContactTombstones.ContainsKey(bob1.State.MultiDeviceAccount.AccountKeyId),
                "contact tombstone converges on the sibling");
            await alice1.ImportEnvelopeAsync(delayedMirror.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId);
            Require(alice1.State.Contacts.Count == 0 && alice1.State.MultiDeviceAccount!.ContactTombstones.Count == 1,
                "delayed own-device chat mirror cannot implicitly resurrect a contact tombstone");
            var staleSnapshot = Seal(native, alice2, alice1, "contact-stale-after-delete", "contact_sync", new { contacts = new[] { new { contact,
                remark = "stale live contact", revision = 101, author_device_id = alice2.State.DeviceId, deleted = false } } }, 925);
            await alice1.ImportEnvelopeAsync(staleSnapshot.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId);
            Require(alice1.State.Contacts.Count == 0, "stale live snapshot cannot resurrect a deleted contact");
            await alice2.ImportContactAsync(bob1.ExportOwnContactJson(), "explicit re-add");
            var restoredPayload = ((JsonElement)Invoke(alice2, "ContactSyncEventCore")!).GetProperty("payload");
            var restoredSnapshot = Seal(native, alice2, alice1, "contact-readded", "contact_sync", restoredPayload, 926);
            await alice1.ImportEnvelopeAsync(restoredSnapshot.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId);
            Require(alice1.State.Contacts.Single().Remark == "explicit re-add" && alice1.State.MultiDeviceAccount!.ContactTombstones.Count == 0,
                "explicit re-add with a higher revision removes the tombstone on both devices");

            var invalidConversation = Seal(native, alice2, bob1, "invalid-conversation", "chat_text", new { text = "must not enter group", peer_account_contact = Element(bob1.ExportOwnContactJson()) }, 930,
                conversationOverride: "grp-unauthorized");
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => bob1.ImportEnvelopeAsync(invalidConversation.GetProperty("envelope_b64").GetString()!, alice2.State.Identity.KeyId));
            Require(!bob1.State.Messages.Any(item => item.Text == "must not enter group"), "private chat cannot spoof a group conversation");

            var bad = bobEnvelope.EnvelopeBase64[..^4] + "AAAA";
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => bob2.ImportEnvelopeAsync(bad, alice2.State.Identity.KeyId));
            var bob2Envelope = targets.Single(item => item.RecipientKeyId == bob2.State.Identity!.KeyId);
            var beforeRead = bob1.State.PendingEnvelopes.Select(item => item.EnvelopeId).ToHashSet();
            Require(await bob1.MarkConversationReadAsync(bobImported.Message.ConversationId) > 0 &&
                stores[bob1].Read().MultiDeviceAccount!.PendingReadIds.Contains(sent.LogicalMessageId!),
                "marking read persists a sender-qualified ID before transport");
            await InvokeAsync<JsonElement>(bob1, "LookupMultiDeviceRosterCoreAsync", bob1.State.MultiDeviceAccount.AccountKeyId, CancellationToken.None, false);
            await (Task)Invoke(bob1, "StageMultiDeviceReadSyncCoreAsync", CancellationToken.None)!;
            var syncRead = stores[bob1].Read().PendingEnvelopes.Single(item => !beforeRead.Contains(item.EnvelopeId));
            Require(syncRead.RecipientKeyId == bob2.State.Identity!.KeyId && stores[bob1].Read().MultiDeviceAccount!.PendingReadIds.Count == 0,
                "read intent is exchanged for an encrypted envelope addressed only to our other device");
            await bob2.ImportEnvelopeAsync(syncRead.EnvelopeBase64, bob1.State.Identity.KeyId);
            Require(stores[bob2].Read().MultiDeviceAccount!.EarlyReadIds.Contains(sent.LogicalMessageId!),
                "a read event survives an out of order mailbox");
            await bob2.ImportEnvelopeAsync(bob2Envelope.EnvelopeBase64, alice2.State.Identity.KeyId);
            Require(stores[bob2].Read().Messages.Single(m => m.LogicalMessageId == sent.LogicalMessageId).IsRead &&
                !bob2.State.MultiDeviceAccount!.EarlyReadIds.Contains(sent.LogicalMessageId!) &&
                bob2.State.MultiDeviceAccount.PendingReadIds.Count == 0,
                "read-before-message applies once without a read echo");
            Require(bob2.State.Messages.Any(item => item.Text == "phone is off"), "poison does not prevent the following valid envelope");

            var deferredBinding = new HaEnvelopeBinding("deferred-op", alice2.State.Identity.KeyId, bob2.State.Identity!.KeyId, "deferred-id", bob2Envelope.Ha!.EnvelopeSha256, "1");
            bob2.State.RecipientResultOutbox.Add(new(deferredBinding.SenderKeyId, deferredBinding.RecipientKeyId, deferredBinding.EnvelopeId,
                deferredBinding.EnvelopeSha256, HaDeliveryState.Deferred, "WAIT", 1, "deferred-result", "2", BusinessApplied: false));
            Invoke(bob2, "StageRejectedHaResultCore", deferredBinding, "INVALID_ENVELOPE");
            var upgraded = bob2.State.RecipientResultOutbox.Single(item => item.EnvelopeId == "deferred-id");
            Require(upgraded.Outcome == HaDeliveryState.Rejected && upgraded.ResultSequence == "3", "Deferred upgrades to durable Rejected with a higher result sequence");

            var recovered = await NewEngine("alice-recovered");
            await recovered.RestoreMultiDeviceAccountAsync("Alice", aliceCreated.RecoveryPhrase.Value, false);
            Require(recovered.State.MultiDeviceAccount!.OwnRosterJson != alice1.State.MultiDeviceAccount!.OwnRosterJson &&
                recovered.State.Identity!.KeyId != alice1.State.Identity.KeyId && recovered.State.Identity.KeyId != aliceCreated.Identity.KeyId,
                "recovery phrase restores root authorization and adds a fresh independent device");
            await recovered.ImportContactAsync(bob1.ExportOwnContactJson());
            await recovered.SendTextAsync(bob1.State.MultiDeviceAccount.AccountKeyId, "recovered fresh device");
            Require(relay.Messages.Any(item => item.Ha?.SenderKeyId == recovered.State.Identity!.KeyId), "recovered identity never sends as the root account actor");
            var retryPrimary = await NewEngine("publication-retry-primary");
            await retryPrimary.CreateMultiDeviceAccountAsync("Publication retry");
            await retryPrimary.ImportContactAsync(bob1.ExportOwnContactJson());
            var originalOperation = retryPrimary.State.MultiDeviceAccount!.RosterPublicationOperationId;
            relay.LoseNextPublicationReply = true;
            await MustThrow<IOException>(() => retryPrimary.SendTextAsync(bob1.State.MultiDeviceAccount.AccountKeyId, "first publish retry"));
            Require(!retryPrimary.State.MultiDeviceAccount.RosterPublished && retryPrimary.State.MultiDeviceAccount.RosterPublicationOperationId == originalOperation,
                "unknown publication outcome keeps its durable operation ID without claiming success");
            await retryPrimary.SendTextAsync(bob1.State.MultiDeviceAccount.AccountKeyId, "first publish retry");
            Require(retryPrimary.State.MultiDeviceAccount.RosterPublished && retryPrimary.State.MultiDeviceAccount.RosterPublicationOperationId is null,
                "response-loss retry recovers the committed publication and clears completed operation ID");
            var retrySecondary = await NewEngine("publication-retry-secondary");
            var retryRequest = await retrySecondary.CreateDeviceLinkRequestAsync();
            var retryChallenge = Element(retryRequest).GetProperty("challenge").GetString()!;
            relay.LoseNextPublicationReply = true;
            await MustThrow<IOException>(() => retryPrimary.ApproveDeviceLinkAsync(retryRequest, retryChallenge));
            var retryMutationOperation = retryPrimary.State.MultiDeviceAccount.RosterPublicationOperationId;
            Require(retryMutationOperation is not null && retryMutationOperation != originalOperation, "a new signed roster uses a fresh publication operation ID");
            var retriedCompletion = await retryPrimary.ApproveDeviceLinkAsync(retryRequest, retryChallenge);
            var tamperedRetry = JsonNode.Parse(retryRequest)!;
            tamperedRetry["signature"] = "invalid";
            await MustThrow<EnvelopeNativeException>(() =>
                retryPrimary.ApproveDeviceLinkAsync(tamperedRetry.ToJsonString(), retryChallenge));
            await retrySecondary.CompleteDeviceLinkAsync(retriedCompletion);
            await MustThrow<InvalidOperationException>(() => retrySecondary.CompleteDeviceLinkAsync(retriedCompletion));
            Require(Element(retryPrimary.State.MultiDeviceAccount.OwnRosterJson).GetProperty("devices").GetArrayLength() == 2,
                "lost approval response can be recovered without duplicate certificate or roster entries");
            relay.LoseNextPublicationReply = true;
            await MustThrow<IOException>(() => retryPrimary.RevokeAccountDeviceAsync(retrySecondary.State.DeviceId));
            var revokeOperation = retryPrimary.State.MultiDeviceAccount.RosterPublicationOperationId;
            Require(revokeOperation is not null && revokeOperation != retryMutationOperation, "revocation gets a fresh durable operation ID");
            await retryPrimary.RevokeAccountDeviceAsync(retrySecondary.State.DeviceId);
            var revokedRoster = Element(retryPrimary.State.MultiDeviceAccount.OwnRosterJson);
            Require(revokedRoster.GetProperty("devices").GetArrayLength() == 1 && revokedRoster.GetProperty("revoked_device_ids").EnumerateArray().Any(item => item.GetString() == retrySecondary.State.DeviceId),
                "committed response-loss revocation retries without reinstating the removed device");
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => retrySecondary.SendTextAsync(bob1.State.MultiDeviceAccount.AccountKeyId, "revoked cannot send"));
            var oldAliceRoster = Element(alice1.State.MultiDeviceAccount!.OwnRosterJson);
            var refreshedAliceRoster = await InvokeAsync<JsonElement>(alice2, "LookupMultiDeviceRosterCoreAsync", aliceCreated.Identity.KeyId, CancellationToken.None, false);
            var watermark = alice2.State.MultiDeviceAccount!.RosterVersions[aliceCreated.Identity.KeyId];
            var reloaded = await NewEngine("alice-reloaded-watermark", stores[alice2]);
            reloaded.DeviceRosterLookupForVerification = (_, _, _) => Task.FromResult(JsonSerializer.SerializeToElement(new { roster = oldAliceRoster, object_version = "2" }));
            await MustThrow<EnvelopeNativeException>(() => InvokeAsync<JsonElement>(reloaded, "LookupMultiDeviceRosterCoreAsync", aliceCreated.Identity.KeyId, CancellationToken.None, false));
            Require(reloaded.State.MultiDeviceAccount!.RosterVersions[aliceCreated.Identity.KeyId] == watermark,
                "persisted roster watermark rejects a network rollback after process reload");
            var changedSameVersion = native.MultiDevice(JsonSerializer.Serialize(new { op = "create_roster",
                root_identity_json = alice1.State.MultiDeviceAccount.RootIdentityJson, roster_version = watermark,
                devices = refreshedAliceRoster.GetProperty("devices"), revoked_device_ids = refreshedAliceRoster.GetProperty("revoked_device_ids"),
                now_unix_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), roster_expires_at_unix_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() + 365L * 24 * 60 * 60 * 1000 })).GetProperty("roster");
            reloaded.DeviceRosterLookupForVerification = (_, _, _) => Task.FromResult(JsonSerializer.SerializeToElement(new { roster = changedSameVersion, object_version = "3" }));
            await MustThrow<System.Security.Cryptography.CryptographicException>(() => InvokeAsync<JsonElement>(reloaded, "LookupMultiDeviceRosterCoreAsync", aliceCreated.Identity.KeyId, CancellationToken.None, false));
            Require(reloaded.State.MultiDeviceAccount.RosterVersions[aliceCreated.Identity.KeyId] == watermark,
                "same-version differently signed roster content never replaces a persisted directory");
            var account = await NewEngine("unicode-root");
            var unicodeRoot = await account.CreateMultiDeviceAccountAsync("王😊");
            await account.ImportContactAsync(bob1.ExportOwnContactJson());
            await account.SendTextAsync(bob1.State.MultiDeviceAccount.AccountKeyId, "roster published");
            var old = await NewEngine("before-recovery");
            await old.CreateMultiDeviceAccountAsync("local");
            var previousIdentity = old.State.Identity!.KeyId;
            await old.ImportContactAsync(bob1.ExportOwnContactJson(), "keep until durable");
            relay.LoseNextPublicationReply = true;
            await MustThrow<IOException>(() => old.RestoreMultiDeviceAccountAsync("王😊", unicodeRoot.RecoveryPhrase.Value, true));
            var pending = stores[old].Read().PendingAccountRecovery!;
            Require(old.State.Identity!.KeyId == previousIdentity && pending.AccountKeyId == unicodeRoot.Identity.KeyId,
                "lost recovery response keeps old authenticated state and a durable new device");
            stores[old].FailWhen = state => state.Identity?.KeyId == pending.Device.KeyId;
            await MustThrow<IOException>(() => old.RestoreMultiDeviceAccountAsync("王😊", unicodeRoot.RecoveryPhrase.Value, true));
            Require(old.State.Identity!.KeyId == previousIdentity && stores[old].Read().Identity!.KeyId == previousIdentity &&
                    old.State.Contacts.Single().Remark == "keep until durable",
                "failed recovery installation never persists a blank identity or wipes the original contacts");
            stores[old].FailWhen = null;
            var resumed = await NewEngine("recovery-reloaded", stores[old]);
            await resumed.RestoreMultiDeviceAccountAsync("王😊", unicodeRoot.RecoveryPhrase.Value, true);
            Require(resumed.State.Identity!.KeyId == pending.Device.KeyId && resumed.State.MultiDeviceAccount!.RosterPublished &&
                resumed.State.PendingAccountRecovery is null && resumed.State.Contacts.Count == 0 &&
                Element(resumed.State.MultiDeviceAccount.OwnRosterJson).GetProperty("devices").GetArrayLength() == 2,
                "recovery after restart reuses the one committed grant even for non-BMP account names");
            await VerifyEarlyMirrorAsync(native, account, resumed, bob1);
            var winner = await NewEngine("approved-concurrently");
            var contender = await NewEngine("conflicting-proposal");
            var firstRequest = await winner.CreateDeviceLinkRequestAsync();
            var secondRequest = await contender.CreateDeviceLinkRequestAsync();
            account.DeviceRosterPublishForVerification = async (_, _, _, token) =>
            {
                await resumed.ApproveDeviceLinkAsync(firstRequest, Element(firstRequest).GetProperty("challenge").GetString()!, token);
                throw new EnvelopeHaServerException("OBJECT_VERSION_CONFLICT", HttpStatusCode.Conflict);
            };
            await MustThrow<InvalidOperationException>(() => account.ApproveDeviceLinkAsync(secondRequest,
                Element(secondRequest).GetProperty("challenge").GetString()!));
            account.DeviceRosterPublishForVerification = relay.Publish;
            Require(account.State.MultiDeviceAccount is { RosterPublished: true, RosterPublicationOperationId: null } &&
                Element(account.State.MultiDeviceAccount.OwnRosterJson).GetProperty("devices").EnumerateArray().Any(item =>
                    item.GetProperty("device_id").GetString() == winner.State.PendingDeviceLink!.DeviceId),
                "a rejected local proposal yields to the current signed directory without blocking future sends");
            await account.SendTextAsync(bob1.State.MultiDeviceAccount.AccountKeyId, "after concurrent update");
            Require(account.P2pStatus is null && resumed.P2pStatus is null,
                "multi-device accounts do not require or start legacy P2P listeners");
            await VerifyRetryFixture();
            Console.WriteLine("[PASS] Recovery restart, contact rollback and ordering, deferred retries, terminal states and expiry");
            Console.WriteLine("[PASS] Multi-device account binding, independent native messaging, mirrors, transactions, logical scope, Lamport merge, poison and recovery");
        }
        finally
        {
            foreach (var engine in engines) await engine.DisposeAsync();
            var expectedRoot = Path.GetFullPath(Path.Combine(Path.GetTempPath(), "Envelope.Windows.MultiDeviceVerification"));
            if (!keepScratch && root.StartsWith(expectedRoot + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) && Directory.Exists(root))
                Directory.Delete(root, recursive: true);
        }
    }

    private static async Task VerifyDeferredAfterExpiryAsync(EnvelopeNativeClient native, EnvelopeClientEngine sender,
        EnvelopeClientEngine recipient, PendingEnvelopeRecord child, string contact)
    {
        var protocol = new EnvelopeHaProtocol(native);
        var pending = sender.State.PendingEnvelopes;
        var index = pending.FindIndex(item => item.EnvelopeId == child.EnvelopeId);
        var original = pending[index];
        var expired = original with
        {
            Ha = original.Ha! with { DeliveryState = HaDeliveryState.Expired, ExpiryReceiptJson = "verified-expiry" },
        };
        pending[index] = expired;
        var result = new HaRecipientResult(2, child.Ha!.SenderKeyId, child.RecipientKeyId, child.EnvelopeId,
            child.Ha.EnvelopeSha256, "deferred", "WAIT", EnvelopeHaProtocol.Decimal(child.CreatedAtUnixMs),
            "deferred-before-expiry", "1", "");
        var signed = protocol.SignResult(recipient.State.Identity!.IdentityJson, result);
        var updated = await InvokeAsync<bool>(sender, "ApplyRecipientResultCoreAsync", child.EnvelopeId, signed,
            contact, CancellationToken.None);
        Require(!updated && pending[index] == expired, "status can carry expiry and an earlier Deferred without blocking later proofs");
        pending[index] = original;
    }

    private static async Task VerifyContactRollbackAsync(EnvelopeClientEngine engine, Store store, EnvelopeClientEngine peer)
    {
        var contact = engine.State.Contacts.Single();
        var sync = JsonSerializer.Serialize(engine.State.MultiDeviceAccount);
        store.FailWhen = _ => true;
        try
        {
            await MustThrow<IOException>(() => engine.UpdateContactRemarkAsync(contact.KeyId, "lost edit"));
            await MustThrow<IOException>(() => engine.ImportHumanVerifiedContactAsync(peer.ExportOwnContactJson(), "unconfirmed"));
            await MustThrow<IOException>(() => engine.ImportContactAsync(peer.ExportOwnContactJson(), "unconfirmed"));
            await MustThrow<IOException>(() => engine.DeleteContactAsync(contact.KeyId));
            await MustThrow<IOException>(() => engine.SetContactHumanVerificationAsync(contact.KeyId, !contact.HumanVerified));
            Require(engine.State.Contacts.Single() == contact && JsonSerializer.Serialize(engine.State.MultiDeviceAccount) == sync,
                "failed local edits restore trust, remark, tombstones, Lamport stamps, and synchronization flag");
        }
        finally { store.FailWhen = null; }
    }

    private static async Task VerifyEarlyMirrorAsync(EnvelopeNativeClient native, EnvelopeClientEngine sender,
        EnvelopeClientEngine recipient, EnvelopeClientEngine peer)
    {
        await InvokeAsync<JsonElement>(sender, "LookupMultiDeviceRosterCoreAsync", sender.State.MultiDeviceAccount!.AccountKeyId, CancellationToken.None, false);
        var contact = Element(peer.ExportOwnContactJson());
        recipient.State.MultiDeviceAccount!.ContactClock = 100;
        var mirrored = Seal(native, sender, recipient, "early-mirror", "chat_text",
            new { text = "before snapshot", peer_account_contact = contact }, 335, peer.State.MultiDeviceAccount!.AccountKeyId);
        await recipient.ImportEnvelopeAsync(mirrored.GetProperty("envelope_b64").GetString()!, sender.State.Identity!.KeyId);
        var snapshot = ((JsonElement)Invoke(recipient, "ContactSyncEventCore")!).GetProperty("payload");
        Require(snapshot.GetProperty("contacts").GetArrayLength() == 0 && recipient.State.Contacts.Count == 1 &&
            recipient.State.MultiDeviceAccount.ContactClock == 100, "mirror label is provisional, never a newer local edit");
        var update = Seal(native, sender, recipient, "first-contact", "contact_sync",
            new { contacts = new[] { new { contact, remark = "authored", revision = 1, author_device_id = sender.State.DeviceId } } }, 336);
        await recipient.ImportEnvelopeAsync(update.GetProperty("envelope_b64").GetString()!, sender.State.Identity!.KeyId);
        Require(recipient.State.Contacts.Single().Remark == "authored", "late authoritative snapshot supersedes a provisional label");
    }

    private static async Task VerifyDeferredDeviceEnvelopeAsync(EnvelopeNativeClient native, EnvelopeClientEngine sender,
        EnvelopeClientEngine recipient)
    {
        var senderKey = sender.State.Identity!.KeyId;
        var payload = new { text = "retry deferred", peer_account_contact = Element(recipient.ExportOwnContactJson()) };
        var envelope = Seal(native, sender, recipient, "deferred-event", "chat_text", payload, 1600);
        var opaque = envelope.GetProperty("envelope_b64").GetString()!;
        var id = envelope.GetProperty("envelope_id").GetString()!;
        var before = new HaRecipientResultDescriptor(senderKey, recipient.State.Identity!.KeyId, id,
            HaOutboundState.Hash(opaque), HaDeliveryState.Deferred, "WAIT", 1, "deferred", "1", Replicated: true, BusinessApplied: false);
        recipient.State.RecipientResultOutbox.Add(before);
        await recipient.ImportEnvelopeAsync(opaque, senderKey);
        var after = recipient.State.RecipientResultOutbox.Single(item => item.EnvelopeId == id);
        Require(after is { Outcome: HaDeliveryState.Delivered, ResultSequence: "2", BusinessApplied: true, Replicated: false } &&
            recipient.State.ReceivedCounters.Any(item => item.SenderKeyId == senderKey && item.MessageCounter == 1600),
            "a successful deferred retry records the counter and stages a new delivered proof");
        var reused = Seal(native, sender, recipient, "reused-counter", "chat_text", payload, 1600);
        await MustThrow<System.Security.Cryptography.CryptographicException>(() =>
            recipient.ImportEnvelopeAsync(reused.GetProperty("envelope_b64").GetString()!, senderKey));
        var rejected = Seal(native, sender, recipient, "terminal-rejected", "chat_text", payload, 1601);
        var rejectedBody = rejected.GetProperty("envelope_b64").GetString()!;
        recipient.State.RecipientResultOutbox.Add(before with { EnvelopeId = rejected.GetProperty("envelope_id").GetString()!,
            EnvelopeSha256 = HaOutboundState.Hash(rejectedBody), Outcome = HaDeliveryState.Rejected });
        await MustThrow<System.Security.Cryptography.CryptographicException>(() => recipient.ImportEnvelopeAsync(rejectedBody, senderKey));
        var late = Seal(native, sender, recipient, "late-event", "chat_text", payload, 1602);
        await MustThrow<System.Security.Cryptography.CryptographicException>(() => InvokeAsync<EnvelopeImportResult>(recipient,
            "ImportEnvelopeAndPersistCoreAsync", late.GetProperty("envelope_b64").GetString()!, senderKey,
            CancellationToken.None, late.GetProperty("envelope_id").GetString(), 1L));
        Require(recipient.State.Messages.Count(item => item.Text == payload.text) == 1,
            "late, rejected and replayed copies produce no extra business events");
        recipient.State.Messages.RemoveAll(item => item.EnvelopeId == id);
        Require((await recipient.ImportEnvelopeAsync(opaque, senderKey)).Duplicate &&
            !recipient.State.Messages.Any(item => item.EnvelopeId == id), "duplicate after deletion does not restore the deleted message");
    }

    private static void VerifyMultiDeviceDeliveryStates(EnvelopeClientEngine engine, ChatMessageRecord message)
    {
        var pending = engine.State.PendingEnvelopes;
        var original = pending.ToArray();
        void Check(HaDeliveryState first, HaDeliveryState second, HaDeliveryState expected)
        {
            var slot = 0;
            for (var i = 0; i < pending.Count; i++)
            {
                var item = pending[i];
                if (item.LogicalMessageId != message.LogicalMessageId) continue;
                var state = item.RecipientAccountKeyId == engine.State.MultiDeviceAccount!.AccountKeyId
                    ? HaDeliveryState.Delivered : slot++ == 0 ? first : second;
                pending[i] = item with { Ha = item.Ha! with { DeliveryState = state } };
            }
            Invoke(engine, "RefreshMultiDeviceDeliveryCore", message.LogicalMessageId, null);
            Require(engine.State.Messages.Single(item => item.LogicalMessageId == message.LogicalMessageId).VerifiedDeliveryState == expected,
                "peer terminal and deferred states ignore own mirrors");
        }
        Check(HaDeliveryState.Rejected, HaDeliveryState.Expired, HaDeliveryState.Expired);
        Check(HaDeliveryState.Rejected, HaDeliveryState.Deferred, HaDeliveryState.Deferred);
        Check(HaDeliveryState.Rejected, HaDeliveryState.Rejected, HaDeliveryState.Rejected);
        Check(HaDeliveryState.Pending, HaDeliveryState.Expired, HaDeliveryState.Pending);
        pending.Clear(); pending.AddRange(original);
        Invoke(engine, "RefreshMultiDeviceDeliveryCore", message.LogicalMessageId, null);
    }

    private static JsonElement Seal(EnvelopeNativeClient native, EnvelopeClientEngine sender, EnvelopeClientEngine recipient,
        string logical, string kind, object payload, ulong counter, string? recipientAccountOverride = null, string? conversationOverride = null)
    {
        var senderRoster = Element(sender.State.MultiDeviceAccount!.OwnRosterJson);
        var recipientRoster = Element(recipient.State.MultiDeviceAccount!.OwnRosterJson);
        var senderCertificate = senderRoster.GetProperty("devices").EnumerateArray().Single(item => item.GetProperty("device_contact").GetProperty("key_id").GetString() == sender.State.Identity!.KeyId);
        var recipientCertificate = recipientRoster.GetProperty("devices").EnumerateArray().Single(item => item.GetProperty("device_contact").GetProperty("key_id").GetString() == recipient.State.Identity!.KeyId);
        var senderAccount = sender.State.MultiDeviceAccount.AccountKeyId;
        var recipientAccount = recipientAccountOverride ?? (kind == "contact_sync" ? senderAccount : recipient.State.MultiDeviceAccount.AccountKeyId);
        var conversation = conversationOverride ?? (kind == "contact_sync" ? senderAccount : "account:" + string.Join(':', new[] { senderAccount, recipientAccount }.Order(StringComparer.Ordinal)));
        return native.MultiDevice(JsonSerializer.Serialize(new { op = "seal", device_identity_json = sender.State.Identity!.IdentityJson,
            sender_certificate = senderCertificate, sender_roster = senderRoster, recipient_certificate = recipientCertificate, recipient_roster = recipientRoster,
            @event = new { version = 1, logical_message_id = logical, conversation_id = conversation, sender_account_id = senderAccount,
                recipient_account_id = recipientAccount, sender_device_id = sender.State.DeviceId, sender_device_generation = 1,
                event_kind = kind, created_at_unix_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), payload },
            message_counter = counter, now_unix_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() }));
    }

    private sealed class Relay(EnvelopeNativeClient native)
    {
        private readonly Dictionary<string, (JsonElement Roster, int Version)> _rosters = new(StringComparer.Ordinal);
        // The HA directory keeps a revoked key indexed to its owner. Lookup
        // returns the current signed roster without the old certificate.
        private readonly Dictionary<string, string> _deviceOwners = new(StringComparer.Ordinal);
        private readonly Dictionary<string, JsonElement> _publicationResults = new(StringComparer.Ordinal);
        public bool LoseNextPublicationReply { get; set; }
        public List<PendingEnvelopeRecord> Messages { get; } = [];
        public Task<JsonElement> Publish(JsonElement roster, string expected, string operationId, CancellationToken token)
        {
            if (_publicationResults.TryGetValue(operationId, out var priorResult)) return Task.FromResult(priorResult);
            var owner = roster.GetProperty("root_contact").GetProperty("key_id").GetString()!;
            var prior = _rosters.GetValueOrDefault(owner);
            Require(expected == prior.Version.ToString(), "directory mutation uses object CAS version");
            native.MultiDevice(JsonSerializer.Serialize(new { op = "verify_roster", roster, expected_root_contact = roster.GetProperty("root_contact"),
                min_roster_version = prior.Version == 0 ? 0 : prior.Roster.GetProperty("roster_version").GetUInt64(), now_unix_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() }));
            foreach (var cert in roster.GetProperty("devices").EnumerateArray())
            {
                var id = cert.GetProperty("device_contact").GetProperty("key_id").GetString()!;
                Require(!_deviceOwners.TryGetValue(id, out var original) || original == owner,
                    "a device key cannot transfer owners");
                _deviceOwners[id] = owner;
            }
            _rosters[owner] = (roster.Clone(), prior.Version + 1);
            var result = JsonSerializer.SerializeToElement(new { protocol_version = 2, status = "replicated", commit_index = "1", object_version = (prior.Version + 1).ToString(), roster });
            _publicationResults[operationId] = result;
            if (LoseNextPublicationReply) { LoseNextPublicationReply = false; throw new IOException("publication committed but response was lost"); }
            return Task.FromResult(result);
        }
        public Task<JsonElement> Lookup(string key, bool byDevice, CancellationToken token)
        {
            var owner = byDevice ? _deviceOwners.GetValueOrDefault(key) : key;
            if (owner is null || !_rosters.TryGetValue(owner, out var match))
                throw new EnvelopeHaServerException("AUTH_FAILED", HttpStatusCode.Forbidden,
                    reason: byDevice ? "UNKNOWN_DEVICE" : "NOT_REGISTERED");
            return Task.FromResult(JsonSerializer.SerializeToElement(new { roster = match.Roster, object_version = match.Version.ToString() }));
        }
    }
    private static void VerifyHaCatchUp(WindowsClientState durable, PendingEnvelopeRecord envelope)
    {
        var binding = EnvelopeHaProtocol.Binding(envelope);
        var descriptor = durable.RecipientResultOutbox.Single(item => item.EnvelopeId == binding.EnvelopeId);
        var deadline = envelope.Ha!.NotAfterUnixMs;
        bool Duplicate(HaRecipientResultDescriptor item) => EnvelopeClientEngine.AlreadyAppliedToAccount(
            durable.MultiDeviceAccount!, [item], binding, deadline);
        Require(Duplicate(descriptor) &&
            !Duplicate(descriptor with { EnvelopeSha256 = "another-body" }) &&
            !Duplicate(descriptor with { SenderKeyId = "another-sender" }) &&
            !Duplicate(descriptor with { RecipientKeyId = "another-receiver" }) &&
            !Duplicate(descriptor with { EnvelopeId = "another-envelope" }) &&
            !Duplicate(descriptor with { LogicalMessageId = "another-message" }) &&
            !Duplicate(descriptor with { ReceivedAtUnixMs = deadline }) &&
            !Duplicate(descriptor with { BusinessApplied = false }) &&
            !Duplicate(descriptor with { Outcome = HaDeliveryState.Deferred }),
            "only the exact persisted pre-deadline device delivery can skip repeat inbox processing");

        var batch = new MailboxSyncResult(100, 100, 0, 20, 0);
        bool Drain(HaRecipientResultDescriptor item) => EnvelopeClientEngine.HasMoreHaResults(batch, [item], binding.RecipientKeyId);
        Require(Drain(descriptor) && !Drain(descriptor with { Replicated = true }) &&
            !Drain(descriptor with { RecipientKeyId = "another-receiver" }) &&
            !Drain(descriptor with { LastSentAtUnixMs = descriptor.ReceivedAtUnixMs }) &&
            !EnvelopeClientEngine.HasMoreHaResults(batch with { Acknowledged = 0 }, [descriptor], binding.RecipientKeyId),
            "quick catch-up requires a full successful batch and remaining unsent results for the same device");
        var actor = binding.RecipientKeyId;
        bool Continue(HaRecipientResultDescriptor item, long now = 300, bool auto = true, bool atEnd = true) =>
            EnvelopeClientEngine.CanContinueResults((actor, 100), now, actor, auto, atEnd, [item]);
        Require(Continue(descriptor) && Continue(descriptor, 2099) && !Continue(descriptor, 2100) &&
            !Continue(descriptor, 99) && !Continue(descriptor, auto: false) && !Continue(descriptor, atEnd: false) &&
            !Continue(descriptor with { Replicated = true }) &&
            !Continue(descriptor with { LastSentAtUnixMs = descriptor.ReceivedAtUnixMs }) &&
            !Continue(descriptor with { RecipientKeyId = "different" }) &&
            !EnvelopeClientEngine.CanContinueResults(null, 300, actor, true, true, [descriptor]) &&
            !EnvelopeClientEngine.CanContinueResults(("another", 100), 300, actor, true, true, [descriptor]),
            "a receipt continuation never crosses a device, cursor, manual pull, or expired budget");
    }

    private static async Task VerifySendPriorityAsync(EnvelopeNativeClient native, Store original,
        PendingEnvelopeRecord incoming, Relay relay, string root)
    {
        // Keep signing, roster checks and encryption real. Only the fixture's
        // server-side proofs and transport are simulated in process.
        var proxy = DispatchProxy.Create<IEnvelopeNativeClient, HaProtocolVerification.HaNativeProxy>();
        var bridge = (HaProtocolVerification.HaNativeProxy)(object)proxy;
        bridge.OtherCalls = native;
        bridge.Dispatch = input =>
        {
            var command = Element(input);
            return command.GetProperty("op").GetString() switch
            {
                "verify_config" => command.GetProperty("config"),
                "verify_status" => command.GetProperty("status"),
                "verify_receipt" => command.GetProperty("receipt"),
                _ => native.HaV2(input),
            };
        };
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var config = new HaClusterConfig(2, "send-priority", "1", "1",
            [new("S1", "https://relay.test/", "key", "disk")], ["S1", "S2", "Q"],
            (now - 1000).ToString(), (now + 60000).ToString(), "offline");
        foreach (var scenario in new[] { "automatic", "manual", "cancelled" })
        {
            var store = new Store();
            await store.SaveAsync(original.Read());
            var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var resume = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var nonces = new HashSet<string>();
            var results = 0;
            var pulls = 0;
            var sendStarted = false;
            var serveReceipts = false;
            HttpResponseMessage Reply(object body) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(body)) };
            using var http = new HttpClient(new HaProtocolVerification.TestHandler(async (request, token) =>
            {
                var uri = request.RequestUri!;
                if (uri.AbsolutePath == "/v2/cluster/config") return Reply(config);
                if (uri.AbsolutePath == "/v2/cluster/status")
                    return Reply(new HaClusterStatus(2, config.ClusterId, "1", "1", "S1", "disk", Uri.UnescapeDataString(uri.Query[7..]),
                        "leader", "normal", "S1", "1", "1", "1", true, "OK", now.ToString(), (now + 60000).ToString(), ["account-devices","ha-v2"], "offline"));
                var auth = Element(await request.Content!.ReadAsStringAsync(token)).GetProperty("auth");
                Require(nonces.Add(auth.GetProperty("nonce").GetString()!), "resume signs fresh requests");
                if (uri.AbsolutePath.EndsWith("/pull"))
                {
                    if (++pulls == 1)
                    {
                        entered.SetResult();
                        await resume.Task.WaitAsync(token);
                    }
                    return Reply(new { protocol_version = 2, items = new[] { new
                    {
                        binding = EnvelopeHaProtocol.Binding(incoming), envelope_b64 = incoming.EnvelopeBase64, receipt = new { },
                    } } });
                }
                if (uri.AbsolutePath.EndsWith("/results"))
                {
                    Require(store.Read().RecipientResultOutbox.Single().SignedResultJson is not null,
                        "result signature is durable before upload");
                    results++;
                    return Reply(new { protocol_version = 2, status = "replicated", commit_index = "2" });
                }
                if (uri.AbsolutePath.EndsWith("/status"))
                {
                    if (!serveReceipts) return Reply(new { items = Array.Empty<object>() });
                    var saved = store.Read();
                    return Reply(new { items = HaDeliveryPolling.Select(saved.PendingEnvelopes, saved.HaDeliveryPollCursor)
                        .Select(child => new { binding = EnvelopeHaProtocol.Binding(child),
                            receipt = new { storage_state = "replicated", delivery_state = "pending" } }).ToArray() });
                }
                throw new InvalidOperationException("unexpected request in offline priority test");
            }));
            var paths = new EnvelopePaths(Path.Combine(root, scenario, "profile"), Path.Combine(root, scenario, "local"));
            var trace = new System.Collections.Concurrent.ConcurrentQueue<string>();
            await using var engine = new EnvelopeClientEngine(proxy, store, paths, new DiagnosticLogService(paths.Logs),
                null, new("admin", ["https://relay.test/"], config.ClusterId), http)
                { TimingForVerification = (stage, _, _) => trace.Enqueue(stage) };
            engine.DeviceRosterLookupForVerification = relay.Lookup;
            engine.DeviceEnvelopeDeliveryForVerification = (_, _) => Task.FromResult(new DeliveryResult("offline", DeliveryState.Pending, "test"));
            engine.DeviceSendPhaseForVerification = stage =>
            {
                if (stage != "engine") return;
                sendStarted = true;
                Require(results == (scenario == "manual" ? 1 : 0), "only automatic synchronization yields before the next transaction");
            };
            await engine.InitializeAsync();
            var sync = scenario == "manual" ? engine.SynchronizeAsync() : engine.SynchronizeAutomaticallyAsync();
            await entered.Task.WaitAsync(TimeSpan.FromSeconds(5));
            using var cancel = new CancellationTokenSource();
            var send = engine.SendTextAsync(engine.State.Contacts.Single().KeyId, "priority", cancel.Token);
            Require(!send.IsCompleted && !sendStarted, "send cannot interrupt an active signed request");
            if (scenario == "cancelled")
            {
                cancel.Cancel();
                await MustThrow<OperationCanceledException>(() => send);
            }
            resume.SetResult();
            var first = await sync;
            if (scenario != "cancelled") await send;
            Require(first.YieldedForSend == (scenario == "automatic"), "manual synchronization and cancelled sends never yield");
            if (first.YieldedForSend)
            {
                Require(first.Pulled == 0 && results == 0 && !store.Read().RecipientResultOutbox.Single().Replicated,
                    "yield preserves the unapplied page and outstanding result");
                await engine.WaitForNextAutomaticSyncAsync(first, default).WaitAsync(TimeSpan.FromSeconds(1));
                first = await engine.SynchronizeAsync();
            }
            Require(first.Duplicates == 1 && results == 1 && store.Read().RecipientResultOutbox.Single().Replicated &&
                pulls == (scenario == "automatic" ? 2 : 1), "recovery revalidates the page and confirms the result once");
            Require(trace.Count(stage => stage == "http_pull") == pulls &&
                trace.Count(stage => stage == "http_results") == 1 &&
                trace.Count(stage => stage == "send_wait") == 1 &&
                trace.Count(stage => stage == "send_gate") == (scenario == "cancelled" ? 0 : 1) &&
                trace.All(stage => stage.All(c => char.IsAsciiLetterLower(c) || c == '_')),
                "pull, result and send gate timing labels contain no dynamic inputs");
            if (scenario == "automatic")
            {
                serveReceipts = true;
                var before = store.Read();
                var saves = store.Saves;
                Require(before.PendingEnvelopes.Count >= 3, "several independent children awaiting verification");
                store.FailWhen = state => state.PendingEnvelopes.Any(child => child.Ha?.StorageState == HaStorageState.Replicated);
                await MustThrow<IOException>(() => engine.SynchronizeAsync());
                store.FailWhen = null;
                Require(engine.State.PendingEnvelopes.SequenceEqual(before.PendingEnvelopes) &&
                    engine.State.Messages.SequenceEqual(before.Messages) && engine.State.HaDeliveryPollCursor == before.HaDeliveryPollCursor &&
                    store.Saves == saves, "failed page commit restores every child, logical message and cursor");
                await engine.SynchronizeAsync();
                Require(store.Saves == saves + 1 && store.Read().PendingEnvelopes.All(child => child.Ha?.StorageState == HaStorageState.Replicated),
                    "one read-only status response persists all verified receipts in one atomic slot");
                await engine.SynchronizeAsync();
                Require(store.Saves == saves + 1, "unchanged receipt replay performs no additional save");
                Require(before.HaDeliveryPollCursor is null && store.Read().HaDeliveryPollCursor is null &&
                    trace.Contains("poll_single_unchanged"), "neither empty nor repeated short replies cause cursor writes");
                await engine.DisposeAsync();
                await VerifyPollRestartAsync(proxy, store, paths, relay, http, config.ClusterId);
            }
        }
    }

    private static async Task VerifyPollRestartAsync(IEnvelopeNativeClient native, Store store, EnvelopePaths paths,
        Relay relay, HttpClient http, string clusterId)
    {
        var saved = store.Read();
        var template = saved.PendingEnvelopes.First();
        saved.PendingEnvelopes.Clear();
        for (var i = 0; i < 101; i++)
            saved.PendingEnvelopes.Add(template with
            {
                EnvelopeId = $"00000000-0000-4000-8000-{i:D12}",
                Ha = template.Ha! with { OperationId = Guid.NewGuid().ToString("N") },
            });
        await store.SaveAsync(saved);
        var saves = store.Saves;
        var trace = new List<string>();
        using var cancel = new CancellationTokenSource();
        var cancelOnReceipt = false;
        EnvelopeClientEngine Reopen() => new(native, store, paths, new DiagnosticLogService(paths.Logs), null,
            new("admin", ["https://relay.test/"], clusterId), http)
        {
            DeviceRosterLookupForVerification = relay.Lookup,
            TimingForVerification = (stage, _, _) =>
            {
                trace.Add(stage);
                if (cancelOnReceipt && stage == "receipt_verified") cancel.Cancel();
            },
        };
        await using (var failing = Reopen())
        {
            await failing.InitializeAsync();
            store.FailWhen = state => state.HaDeliveryPollCursor is not null;
            await MustThrow<IOException>(() => failing.SynchronizeAsync());
            store.FailWhen = null;
            Require(failing.State.HaDeliveryPollCursor is null && store.Read().HaDeliveryPollCursor is null &&
                store.Saves == saves && !trace.Contains("poll_cursor_saved"), "failed cursor commit cannot advance the page");
        }
        foreach (var index in new[] { 99, 100, 99 })
        {
            await using var engine = Reopen();
            await engine.InitializeAsync();
            await engine.SynchronizeAsync();
            Require(store.Read().HaDeliveryPollCursor == saved.PendingEnvelopes[index].EnvelopeId &&
                store.Saves == ++saves, "each restart continues from the previous committed multi-page cursor");
        }
        Require(trace.Count(stage => stage == "poll_cursor_saved") == 3 && trace.Count(stage => stage == "poll_multi_page") == 4,
            "multi-page probes distinguish committed cursors from write failures");

        // Drop to exactly one page and change a receipt below the stale
        // cursor. A cursor-filtered request would now skip that binding.
        saved = store.Read();
        saved.PendingEnvelopes.RemoveAt(0);
        var first = saved.PendingEnvelopes[0];
        saved.PendingEnvelopes[0] = first with
        {
            Ha = first.Ha! with { StorageState = HaStorageState.LocalPending, CommitReceiptJson = null },
        };
        await store.SaveAsync(saved);
        saves = store.Saves;
        await using (var failing = Reopen())
        {
            await failing.InitializeAsync();
            store.FailWhen = state => state.PendingEnvelopes[0].Ha!.StorageState == HaStorageState.Replicated;
            await MustThrow<IOException>(() => failing.SynchronizeAsync());
            store.FailWhen = null;
            Require(failing.State.PendingEnvelopes[0] == saved.PendingEnvelopes[0] &&
                store.Read().PendingEnvelopes[0] == saved.PendingEnvelopes[0] && store.Saves == saves,
                "single-page proof changes are rolled back after a failed save");
        }
        await using var restored = Reopen();
        await restored.InitializeAsync();
        await restored.SynchronizeAsync();
        Require(store.Saves == saves + 1 && store.Read().PendingEnvelopes[0] == first &&
            store.Read().HaDeliveryPollCursor == saved.HaDeliveryPollCursor,
            "a restart persists a real proof change and leaves the dormant cursor untouched");
        trace.Clear();
        await restored.SynchronizeAsync();
        Require(store.Saves == saves + 1 && trace.Count(stage => stage == "receipt_verified") == 100 &&
            trace.Contains("poll_single_unchanged"), "single-page replay rechecks all 100 proofs without a rewrite");
        cancelOnReceipt = true;
        await MustThrow<OperationCanceledException>(() => restored.SynchronizeAsync(cancel.Token));
        Require(store.Saves == saves + 1 && store.Read().HaDeliveryPollCursor == saved.HaDeliveryPollCursor,
            "cancelling a clean replay cannot write a cursor");
        Console.WriteLine("[PASS] Delivery polling single-page replay, multi-page rotation, failed saves, restarts and cancellation");
    }

    private static async Task VerifyReadyStoreRepliesAsync(EnvelopeNativeClient native, Store original, Relay relay, string root)
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var config = new HaClusterConfig(2, "ready-replies", "1", "1",
            [new("S1", "https://relay.test/", "key", "disk")], ["S1", "S2", "Q"],
            (now - 1000).ToString(), (now + 60000).ToString(), "offline");
        foreach (var name in new[] { "routed-ready", "routed-bad-proof", "routed-cancel", "routed-write-once",
                     "ready", "fast-siblings", "slow-last", "slow-second", "fast-then-slow", "bad-proof",
                     "busy", "busy-first", "busy-during-wait", "write-once", "write-always", "cancel", "cancel-during-wait",
                     "expired", "expired-busy", "expired-conflict", "expired-discovery-busy", "expired-invalid",
                     "expired-cancel", "expired-long-busy", "expired-sign-failure", "expired-save-failure", "mid-expiry" })
        {
            var routed = name.StartsWith("routed-", StringComparison.Ordinal);
            var scenario = routed ? name["routed-".Length..] : name;
            var lookups = 0;
            var forwarded = 0;
            var blocked = scenario is "slow-last" or "slow-second" or "fast-then-slow";
            var busyChild = scenario switch { "busy-first" or "expired-busy" => 0, "busy" or "busy-during-wait" => 1, _ => -1 };
            var expired = scenario.StartsWith("expired", StringComparison.Ordinal);
            var discoveryFailure = scenario is "expired-discovery-busy" or "expired-invalid" or "expired-save-failure";
            var beforeStoreFailure = discoveryFailure || scenario == "expired-sign-failure";
            var failedSignature = false;
            var failedWatermark = false;
            var statusReads = 0;
            var refreshStages = new List<string>();
            var allStarted = new TaskCompletionSource();
            EnvelopeHaServerClient? server = null;
            void ExpireProof()
            {
                // Age only the in-memory proof. The production client must
                // rediscover through the ordinary signed request path.
                var field = typeof(EnvelopeHaServerClient).GetField("_status", BindingFlags.NonPublic | BindingFlags.Instance)!;
                var status = (HaClusterStatus)field.GetValue(server)!;
                field.SetValue(server, status with { ExpiresAt = (DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - 1).ToString() });
            }
            var seed = original.Read();
            seed.MultiDeviceAccount!.ContactSyncDirty = false;
            var store = new Store();
            await store.SaveAsync(seed);
            using var cancel = new CancellationTokenSource();
            var last = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            // Release fast responses from the wait observation itself. This
            // avoids races against a small sleep on a busy build worker.
            var fast = new TaskCompletionSource();
            var waitCount = 0;
            var resumeCount = 0;
            var timeoutCount = 0;
            var elapsed = new System.Diagnostics.Stopwatch();
            var firstCommit = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var attempts = new List<string>();
            var nonces = new HashSet<string>();
            var checkedIds = new List<string>();
            var stagingWrites = new List<(ulong Counter, int Children)>();
            var saves = new List<int>();
            var completed = new List<int>();
            WindowsClientState? staged = null;
            PendingEnvelopeRecord[] Children(WindowsClientState state) => state.PendingEnvelopes
                .Where(child => child.ChildCount == 3).OrderBy(child => child.ChildIndex).ToArray();
            int Replicated(WindowsClientState state) => Children(state).Count(child => child.Ha!.StorageState == HaStorageState.Replicated);

            // Each synthetic proof must match the binding passed to the
            // verifier. Device encryption, request signing and rosters are real.
            var proxy = DispatchProxy.Create<IEnvelopeNativeClient, HaProtocolVerification.HaNativeProxy>();
            var bridge = (HaProtocolVerification.HaNativeProxy)(object)proxy;
            bridge.OtherCalls = native;
            bridge.Dispatch = input =>
            {
                var command = Element(input);
                switch (command.GetProperty("op").GetString())
                {
                    case "verify_config": return command.GetProperty("config");
                    case "verify_status":
                        if (scenario == "expired-invalid" && statusReads == 2) throw new InvalidDataException("invalid refreshed proof");
                        return command.GetProperty("status");
                    case "sign_request" when scenario == "expired-sign-failure" && !failedSignature:
                        failedSignature = true;
                        throw new InvalidDataException("no signature");
                    case "verify_receipt":
                        var id = command.GetProperty("binding").GetProperty("envelope_id").GetString()!;
                        checkedIds.Add(id);
                        var proof = command.GetProperty("receipt");
                        if (id != proof.GetProperty("envelope_id").GetString()) throw new InvalidDataException("mismatched receipt");
                        if (scenario == "cancel" && checkedIds.Count == 2) cancel.Cancel();
                        return proof;
                    default: return native.HaV2(input);
                }
            };
            HttpResponseMessage Reply(object body) => new(HttpStatusCode.OK) { Content = new StringContent(EnvelopeHaProtocol.Serialize(body)) };
            using var http = new HttpClient(new HaProtocolVerification.TestHandler(async (request, token) =>
            {
                var uri = request.RequestUri!;
                if (uri.AbsolutePath == "/v2/cluster/config") return Reply(config);
                if (uri.AbsolutePath == "/v2/cluster/status")
                {
                    statusReads++;
                    if (statusReads == 2 && scenario == "expired-discovery-busy")
                    {
                        var busy = new HttpResponseMessage(HttpStatusCode.TooManyRequests) { Content = new StringContent("{}") };
                        busy.Headers.RetryAfter = new(TimeSpan.FromSeconds(30));
                        return busy;
                    }
                    if (statusReads == 2 && scenario == "expired-cancel") cancel.Cancel();
                    var term = statusReads == 2 && scenario == "expired-save-failure" ? "2" : "1";
                    return Reply(new HaClusterStatus(2, config.ClusterId, "1", "1", "S1", "disk", Uri.UnescapeDataString(uri.Query[7..]),
                        "leader", "normal", "S1", term, "1", "1", true, "OK", now.ToString(), (now + 60000).ToString(), ["account-devices","ha-v2"], "offline"));
                }
                if (routed && uri.AbsolutePath == "/v2/routes/lookup")
                {
                    lookups++;
                    return Reply(new { endpoint = (object?)null, object_version = "0" });
                }
                Require(uri.AbsolutePath == "/v2/envelopes", "only in-process store requests expected");
                var auth = Element(await request.Content!.ReadAsStringAsync(token)).GetProperty("auth");
                var operation = auth.GetProperty("operation_id").GetString()!;
                var snapshot = store.Read();
                staged ??= snapshot;
                var child = Children(snapshot).Single(pending => pending.Ha!.OperationId == operation);
                attempts.Add(operation);
                Require(nonces.Add(auth.GetProperty("nonce").GetString()!), "each store attempt is freshly signed");
                if (scenario == "mid-expiry" && child.ChildIndex == 0) ExpireProof();
                if (scenario == "expired" || routed)
                {
                    if (child.ChildIndex == 2) allStarted.TrySetResult();
                    if (child.ChildIndex == 0) await allStarted.Task.WaitAsync(TimeSpan.FromSeconds(2), token);
                }
                if (scenario == "expired-conflict" && child.ChildIndex == 0)
                    return new HttpResponseMessage(HttpStatusCode.Conflict) { Content = new StringContent("{\"code\":\"ID_CONFLICT\"}") };
                if (scenario == "expired-long-busy" && child.ChildIndex == 0)
                {
                    var busy = new HttpResponseMessage(HttpStatusCode.TooManyRequests) { Content = new StringContent("{}") };
                    busy.Headers.RetryAfter = new(TimeSpan.FromSeconds(30));
                    return busy;
                }
                if ((scenario is "slow-last" or "fast-then-slow") && child.ChildIndex == 2 ||
                    (scenario is "slow-second" or "cancel-during-wait") && child.ChildIndex == 1)
                    await last.Task.WaitAsync(token);
                if (scenario == "fast-siblings" && child.ChildIndex > 0 ||
                    scenario == "fast-then-slow" && child.ChildIndex == 1)
                    await fast.Task.WaitAsync(token);
                if (child.ChildIndex == busyChild)
                {
                    if (attempts.Count == busyChild + 1)
                    {
                        if (scenario == "busy-during-wait") await fast.Task.WaitAsync(token);
                        var busy = new HttpResponseMessage(HttpStatusCode.TooManyRequests) { Content = new StringContent("{}") };
                        busy.Headers.RetryAfter = new(TimeSpan.FromMilliseconds(1));
                        return busy;
                    }
                    Require(Replicated(snapshot) == busyChild, "every earlier proof is durable before retry");
                }
                return Reply(new { storage_state = "replicated", delivery_state = "pending",
                    envelope_id = scenario == "bad-proof" && child.ChildIndex == 1 ? "other" : child.EnvelopeId });
            }));
            var paths = new EnvelopePaths(Path.Combine(root, scenario, "profile"), Path.Combine(root, scenario, "local"));
            await using var engine = new EnvelopeClientEngine(proxy, store, paths, new DiagnosticLogService(paths.Logs),
                null, new("admin", ["https://relay.test/"], config.ClusterId), http)
            {
                TimingForVerification = (stage, _, _) =>
                {
                    if (stage == "routed_store_dispatched") forwarded++;
                    if (stage.StartsWith("store_refresh_", StringComparison.Ordinal)) refreshStages.Add(stage);
                    if (stage == "store_batch_wait")
                    {
                        waitCount++;
                        elapsed.Start();
                        if (scenario == "cancel-during-wait") cancel.Cancel();
                        if (scenario is "fast-siblings" or "busy-during-wait" or "fast-then-slow") fast.TrySetResult();
                    }
                    if (stage == "store_batch_timeout") timeoutCount++;
                    if (stage == "store_batch_resume")
                    {
                        elapsed.Stop();
                        resumeCount++;
                    }
                },
            };
            engine.DeviceRosterLookupForVerification = relay.Lookup;
            if (routed) engine.DeviceRouteLoopbackPortForVerification = 19238;
            engine.DeviceSendPhaseForVerification = stage =>
            {
                if (stage == "staged" && expired)
                {
                    staged = store.Read();
                    ExpireProof();
                }
                if (stage != "target") return;
                completed.Add(Replicated(store.Read()));
                firstCommit.TrySetResult();
            };
            await engine.InitializeAsync();
            server = (EnvelopeHaServerClient)Invoke(engine, "RequireHaServerCore")!;
            await server.DiscoverAsync();
            store.FailWhen = state =>
            {
                if (scenario == "expired-save-failure" && state.HaClusterWatermarks.Single().LeaderTerm == "2")
                    return failedWatermark = true;
                if (staged is null)
                {
                    stagingWrites.Add((state.NextMessageCounter, Children(state).Length));
                    return false;
                }
                saves.Add(Replicated(state));
                return scenario == "write-always" || scenario == "write-once" && saves.Count == 1;
            };
            var send = engine.SendTextAsync(engine.State.Contacts.Single().KeyId, scenario, cancel.Token);
            if (blocked)
            {
                try
                {
                    await firstCommit.Task.WaitAsync(TimeSpan.FromSeconds(5));
                    Require(!send.IsCompleted && Replicated(store.Read()) == (scenario == "slow-second" ? 1 : 2),
                        "ready prefix commits while the next child is still blocked");
                }
                finally { last.TrySetResult(); }
            }
            if (scenario is "cancel" or "cancel-during-wait" or "expired-cancel") await MustThrow<OperationCanceledException>(() => send);
            else if (scenario == "write-always") await MustThrow<IOException>(() => send);
            else await send;
            var expectedWaits = blocked || scenario is "fast-siblings" or "cancel-during-wait" or "busy-during-wait" ? 1 : 0;
            Require(waitCount == expectedWaits && resumeCount == waitCount && timeoutCount == (blocked ? 1 : 0),
                "unexpected store wait in " + scenario);
            // Stopwatch includes Windows timer granularity and scheduling.
            // The timeout marker, blocked child and prefix commit are primary.
            if (blocked) Require(elapsed.ElapsedMilliseconds is >= 10 and < 250, "store wait exceeded scheduling tolerance");
            var durable = store.Read();
            if (routed) Require(lookups == 3 && forwarded == 3 && allStarted.Task.IsCompletedSuccessfully,
                "all three independently authorized routes must overlap in " + name);
            var initial = Children(staged!);
            var children = Children(durable);
            var ids = initial.Select(item => item.Ha!.OperationId).ToList();
            if (busyChild >= 0) ids.Add(ids[busyChild]);
            if (beforeStoreFailure) ids.RemoveAt(0);
            if (scenario == "expired-cancel") ids.Clear();
            string[] expectedRefresh = !expired ? [] : scenario == "expired-cancel" ? ["store_refresh_start"] :
                ["store_refresh_start", beforeStoreFailure ? "store_refresh_failed" : "store_refresh_dispatched"];
            Require(refreshStages.SequenceEqual(expectedRefresh) &&
                statusReads == (discoveryFailure ? 3 : expired || scenario == "mid-expiry" ? 2 : 1),
                "unexpected extra discovery or missed refresh in " + scenario);
            Require(stagingWrites.SequenceEqual([(staged!.NextMessageCounter, 0), (staged.NextMessageCounter, 3)]),
                "counter reservation and child staging must remain separate saves before upload");
            Require(initial.Length == 3 && attempts.SequenceEqual(ids) && nonces.Count == attempts.Count &&
                staged!.NextMessageCounter > seed.NextMessageCounter && durable.NextMessageCounter == staged.NextMessageCounter &&
                initial.Select(item => item.EnvelopeBase64).SequenceEqual(children.Select(item => item.EnvelopeBase64)),
                "prewritten counters, ciphertext, order and operation identities survive all outcomes");
            Require(engine.State.PendingEnvelopes.SequenceEqual(durable.PendingEnvelopes) && engine.State.Messages.SequenceEqual(durable.Messages),
                "in-memory children and logical messages match the durable state");
            if (scenario is "cancel" or "cancel-during-wait" or "write-always" or "expired-cancel")
            {
                Require(completed.Count == 0 && children.SequenceEqual(initial) && durable.Messages.SequenceEqual(staged!.Messages) &&
                    (scenario == "write-always" || checkedIds.Count == (scenario == "cancel" ? 2 : 0) && saves.Count == 0),
                    "aborted commit restores the complete staged batch");
                continue;
            }
            if (scenario == "expired-save-failure")
                Require(failedWatermark && durable.HaClusterWatermarks.Single().LeaderTerm == "1" &&
                    engine.State.HaClusterWatermarks.SequenceEqual(durable.HaClusterWatermarks), "watermark rollback");
            if (beforeStoreFailure || scenario is "expired-conflict" or "expired-long-busy")
            {
                Require(completed.Count == 3 && checkedIds.SequenceEqual(initial.Skip(1).Select(child => child.EnvelopeId)) &&
                    children[0].Ha!.StorageState == HaStorageState.LocalPending && children[0].AttemptCount == 1 &&
                    children[0].NextAttemptAtUnixMs is not null && Replicated(durable) == 2 &&
                    saves.SequenceEqual(beforeStoreFailure ? [0, 1, 2] : [0, 2]),
                    "first failure must remain pending without an extra attempt in " + scenario);
                continue;
            }
            Require(completed.Count == 3 && checkedIds.TakeLast(3).SequenceEqual(initial.Select(child => child.EnvelopeId)),
                "all proofs are verified in the original order and each target is reported once");
            if (scenario == "bad-proof")
            {
                Require(saves.SequenceEqual([1, 1, 2]) && Replicated(durable) == 2 &&
                    children[1].Ha!.StorageState == HaStorageState.LocalPending && children[1].NextAttemptAtUnixMs is not null &&
                    children[1].AttemptCount == 1, "invalid proof is isolated and only its child remains retryable");
                continue;
            }
            int[] expected = scenario switch
            {
                "ready" or "fast-siblings" or "expired" => [3], "slow-last" or "fast-then-slow" => [2, 3],
                "slow-second" or "busy-first" or "expired-busy" => [1, 3], "mid-expiry" => [1, 2, 3],
                "write-once" => [3, 1, 2, 3], "busy" or "busy-during-wait" => [1, 2, 3],
                _ => throw new InvalidOperationException(),
            };
            Require(saves.SequenceEqual(expected) && completed[0] == (scenario == "write-once" ? 1 : expected[0]) &&
                Replicated(durable) == 3, "unexpected write or target notification sequence in " + scenario);
        }
        Console.WriteLine("[PASS] Ordered store proofs, fast siblings, bounded wait, retry, cancellation and write rollback");
        Console.WriteLine("[PASS] Expired leader proof, overlapping stores, refresh failures, busy limits and cancellation");
    }

    private sealed class Store : IClientStateStore
    {
        public IClientStateStore? Vault { get; init; }
        private string _state = JsonSerializer.Serialize(new WindowsClientState());
        public int Saves { get; private set; }
        public Func<WindowsClientState, bool>? FailWhen { get; set; }
        public WindowsClientState Read() => JsonSerializer.Deserialize<WindowsClientState>(_state)!;
        public Task<WindowsClientState> LoadAsync(CancellationToken token = default) => Task.FromResult(Read());
        public async Task SaveAsync(WindowsClientState state, CancellationToken token = default)
        {
            if (FailWhen?.Invoke(state) == true) throw new IOException("injected durable-state failure");
            if (Vault != null) await Vault.SaveAsync(state, token);
            _state = JsonSerializer.Serialize(state); Saves++;
        }
        public Task ClearAsync(CancellationToken token = default) { _state = JsonSerializer.Serialize(new WindowsClientState()); return Task.CompletedTask; }
    }
    private static JsonElement Element(string json) => EnvelopeHaProtocol.Element(json);
    private static object? Invoke(EnvelopeClientEngine engine, string name, params object?[] args) =>
        typeof(EnvelopeClientEngine).GetMethod(name, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(engine, args);
    private static Task<T> InvokeAsync<T>(EnvelopeClientEngine engine, string name, params object?[] args) => (Task<T>)Invoke(engine, name, args)!;
    private static bool PermanentPoison(Exception error)
    {
        object?[] args = [error, null];
        return (bool)typeof(EnvelopeClientEngine).GetMethod("TryClassifyPermanentMailboxPoison", BindingFlags.NonPublic | BindingFlags.Static)!.Invoke(null, args)!;
    }
    private static async Task MustThrow<T>(Func<Task> action) where T : Exception
    {
        try { await action(); } catch (T) { return; }
        throw new InvalidOperationException("Expected " + typeof(T).Name);
    }
    private static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }
}
