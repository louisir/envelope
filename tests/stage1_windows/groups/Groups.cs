using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Native;
using Envelope.Windows.Core.Networking;
using Envelope.Windows.Core.Security;
using Envelope.Windows.Services;

internal static partial class Program
{
    static async Task RunGroups(JsonElement cfg, EnvelopeNativeClient native, EnvelopePaths paths,
        DiagnosticLogService diagnostics, SecureClientStateStore store, WindowsClientState state,
        HaDeploymentTrust trust, HttpClient http, string root)
    {
        var me = state.Identity!.KeyId;
        foreach (var row in cfg.GetProperty("contacts").EnumerateArray())
        {
            var json = row.GetProperty("contact").GetString()!;
            var c = native.ParseContact(json);
            Check(c.KeyId != me, "contact");
            if (!state.Contacts.Any(x => x.KeyId == c.KeyId))
                state.Contacts.Add(new StoredContact(c.KeyId, c.DisplayName, json, DeviceId: row.GetProperty("DeviceId").GetString()));
            Check(state.RequireContact(c.KeyId).ContactJson == json, "changed identity");
        }
        Check(state.Contacts.Count == 3 && !state.Settings.AutoSyncEnabled, "isolated group lab");
        await store.SaveAsync(state);
        await using var engine = new EnvelopeClientEngine(native, store, paths, diagnostics, null, trust, http);
        await engine.InitializeAsync();
        Emit(new { ready = me });
        for (int i = 0; i < 480; i++)
        {
            var line = Read();
            if (line == "stop") return;
            var q = JsonSerializer.Deserialize<JsonElement>(line);
            string Arg(string k) => q.TryGetProperty(k, out var el) ? el.GetString()! : "";
            var to = q.TryGetProperty("to", out var targets)
                ? targets.EnumerateArray().Select(x => x.GetString()!).ToArray() : Array.Empty<string>();
            var op = Arg("op");
            var id = Arg("id");
            var reply = new Dictionary<string, object?> { ["seq"] = i };
            try
            {
                switch (op)
                {
                    case "create":
                        id = (await engine.CreateGroupAsync(Arg("name"), Enum.Parse<GroupPolicy>(Arg("policy"), true), to)).Group.GroupId;
                        reply["id"] = id;
                        break;
                    case "invite": await engine.InviteGroupMembersAsync(id, to); break;
                    case "accept": await engine.AcceptGroupInviteAsync(id); break;
                    case "leave":
                    case "decline": await engine.LeaveOrDeclineGroupAsync(id); break;
                    case "remove": await engine.RemoveGroupMemberAsync(id, to.Single()); break;
                    case "endorse": await engine.EndorseGroupMemberAsync(id, to.Single()); break;
                    case "trust":
                    case "untrust": await engine.SetGroupMemberLocalTrustAsync(id, to.Single(), op == "trust"); break;
                    case "rename": await engine.RenameGroupAsync(id, Arg("name")); break;
                    case "avatar": await engine.UpdateGroupAvatarAsync(id, Arg("name")); break;
                    case "text": await engine.SendGroupTextAsync(id, Arg("text")); break;
                    case "file":
                        var file = Path.Combine(root, "d2.bin");
                        await File.WriteAllBytesAsync(file, Enumerable.Range(0,4096).Select(n => (byte)(n%251)).ToArray());
                        await engine.SendGroupFileAsync(id, file);
                        break;
                    case "pull":
                    case "poll": reply["sync"] = await engine.SynchronizeAutomaticallyAsync(); break;
                    case "state": break;
                    default: await RunFiles(op, q, reply, engine, native, root, to); break;
                }
            }
            catch (InvalidOperationException ex) { reply["denied"] = ex.Message; }
            var s = await store.LoadAsync();
            foreach (var item in s.MailboxQuarantine)
                Emit(new { quarantined = item.ReasonCode, detail = item.ReasonDetail });
            foreach (var item in s.DeferredMailboxEnvelopes)
                Emit(new { deferred = item.ReasonCode, detail = item.ReasonDetail });
            Check(s.MailboxQuarantine.Count == 0 && s.DeferredMailboxEnvelopes.Count == 0, "unprocessed group delivery");
            var g = s.Groups.SingleOrDefault(x => x.GroupId == id);
            if (g != null)
                reply["group"] = new {
                    id, name = g.Name, active = g.IsActive, owner = g.OwnerKeyId, epoch = g.Epoch, avatar = g.AvatarSeed,
                    policy = g.Policy.ToString().ToLowerInvariant(),
                    members = s.GroupMembers.Where(x => x.GroupId == id).ToDictionary(x => x.KeyId,
                        x => new[]{ x.Status.ToString().ToLowerInvariant(), x.TrustState.ToString().ToLowerInvariant() }),
                    events = s.GroupEvents.Where(x => x.GroupId == id).Select(x => new object[]{x.EventId,x.Type,x.GroupEpoch}),
                    texts = s.Messages.Where(x => x.ConversationId == id && x.Text.StartsWith("D2-"))
                        .Select(x => new[]{x.Text,x.Direction.ToString().ToLowerInvariant(),x.EnvelopeId})
                };
            if (op == "poll" || (q.TryGetProperty("inventory", out var inv) && inv.GetBoolean()))
            {
                reply["sent"] = s.PendingEnvelopes.ToDictionary(x => x.EnvelopeId, x => new[]{
                    x.RecipientKeyId,x.Ha?.StorageState.ToString().ToLowerInvariant(),x.Ha?.DeliveryState.ToString().ToLowerInvariant()});
                reply["received"] = s.RecipientResultOutbox.Select(x => x.EnvelopeId);
                reply["direct"] = s.PendingEnvelopes
                    .Where(x => x.Ha?.StorageState == HaStorageState.LocalPending &&
                        x.Ha.DeliveryState == HaDeliveryState.Delivered)
                    .Select(x => new { binding = EnvelopeHaProtocol.Binding(x), result = x.Ha!.RecipientResultJson });
            }
            Emit(new { reply });
        }
    }
}
