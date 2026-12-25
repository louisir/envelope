using System.Reflection;
using System.Text.Json;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Acceptance;

// Synthetic state and deterministic save boundaries. Never start the WPF
// client, access a real vault, contact a server, or claim signature coverage.
internal sealed class MemoryStore : IClientStateStore
{
    internal WindowsClientState Current = new();
    internal bool Fail;
    // Only immutable records in these three collections are used by the fixture.
    internal static WindowsClientState Copy(WindowsClientState state) => new()
    {
        DeviceId = state.DeviceId,
        Messages = [..state.Messages],
        PendingEnvelopes = [..state.PendingEnvelopes],
        RecipientResultOutbox = [..state.RecipientResultOutbox],
    };
    public Task<WindowsClientState> LoadAsync(CancellationToken token = default) => Task.FromResult(Copy(Current));
    public Task SaveAsync(WindowsClientState state, CancellationToken token = default)
    {
        if (Fail) throw new IOException();
        Current = Copy(state);
        Program.Tick += 10;
        return Task.CompletedTask;
    }
    public Task ClearAsync(CancellationToken token = default) => throw new NotSupportedException();
}

public class InspectionSlot : DispatchProxy
{
    internal MemoryStore Storage = null!;
    internal int Reads;
    protected override object? Invoke(MethodInfo? method, object?[]? args)
    {
        if (method?.Name != "LoadStateAsync" || method.GetGenericArguments().Single() != typeof(InspectSnapshot) ||
            args?[0] as string != SecureStateSlots.WindowsClientState) throw new InvalidOperationException();
        Reads++;
        return Task.FromResult(new InspectSnapshot(MemoryStore.Copy(Storage.Current), new { }));
    }
}

internal static class Program
{
    internal static long Tick = 100;
    internal static long Now => Tick + 1_800_000_000_000L;
    internal static string SessionId { get; private set; } = Guid.NewGuid().ToString("N");
    internal readonly record struct Stamp(long WallMs, long MonoMs);
    internal static Stamp SampleTime() => new(Now, Tick);
    private static void Require(bool ok)
    {
        if (!ok) throw new InvalidDataException("Unexpected inspection result");
    }

    private static ChatMessageRecord Message(int i, bool mirror) =>
        new(Guid.NewGuid().ToString(), "thread",
            mirror ? MessageDirection.Outgoing : MessageDirection.Incoming,
            "peer", "test", Now, (ulong)(i + 1), $"LABTEST-{i:D3}", "", DeliveryState.Received,
            LogicalMessageId: $"prefix:{Guid.NewGuid():N}");

    private static async Task<object> Check(int count, int mirrors, bool extended)
    {
        var store = new MemoryStore();
        var vault = DispatchProxy.Create<IWindowsSecureStore, InspectionSlot>();
        var slot = (InspectionSlot)vault;
        slot.Storage = store;
        var observer = new Observation(store);
        var old = Message(count, false);
        store.Current.Messages.Add(old);
        var state = await observer.LoadAsync();
        var sent = Message(count + 1, true);
        state.Messages.Add(sent);
        state.PendingEnvelopes.Add(new(sent.EnvelopeId, "peer", "", Now, LogicalMessageId: sent.LogicalMessageId));
        var expected = new Dictionary<string, long>();
        for (int i = 0; i < count; i++)
        {
            var row = Message(i, i >= count - mirrors);
            state.Messages.Add(row);
            if (i == 0)
            {
                store.Fail = true;
                try { await observer.SaveAsync(state); throw new InvalidOperationException(); }
                catch (IOException) { }
                Require(observer.Received(row.EnvelopeId) == null);
                Require((await Read()).Single().GetProperty("envelope_id").GetString() == old.EnvelopeId);
                store.Fail = false;
            }
            expected.Add(row.EnvelopeId, Tick + 10);
            if ((i + 1) % 5 == 0 || i + 1 == count) await observer.SaveAsync(state);
        }
        async Task<JsonElement[]> Read()
        {
            int before = slot.Reads;
            var obj = await observer.InspectAsync("inspect", vault);
            Require(slot.Reads == before + 1);
            return JsonSerializer.SerializeToElement(obj).GetProperty("messages").EnumerateArray().ToArray();
        }
        int Validate(JsonElement[] rows, long? ack, bool afterRestart = false)
        {
            Require(rows.Length == count + 2);
            Require(rows.Count(r => r.GetProperty("ack_replicated").GetBoolean()) ==
                    (ack.HasValue || afterRestart ? count : 0));
            int measured = 0;
            foreach (var row in rows)
            {
                string key = row.GetProperty("envelope_id").GetString()!;
                Require(!row.TryGetProperty("visible_ms", out _));
                Require(row.TryGetProperty("persistence", out var point) == extended);
                if (!extended) continue;
                if (afterRestart || !expected.TryGetValue(key, out var saved))
                {
                    Require(point.ValueKind == JsonValueKind.Null);
                    continue;
                }
                Require(point.GetProperty("mono_session").GetString() == SessionId);
                Require(point.GetProperty("stored_mono_ms").GetInt64() == saved);
                Require(point.GetProperty("stored_ms").GetInt64() == saved + 1_800_000_000_000L);
                Require(!point.TryGetProperty("visible_mono_ms", out _));
                Require(point.GetProperty("ack_mono_ms").Deserialize<long?>() == ack);
                Require(point.GetProperty("ack_ms").Deserialize<long?>() == ack + 1_800_000_000_000L);
                measured++;
            }
            Require(measured == (extended && !afterRestart ? count : 0));
            return measured;
        }
        int savedCount = Validate(await Read(), null);
        foreach (var row in state.Messages.Skip(2))
            state.RecipientResultOutbox.Add(new("peer", "self", row.EnvelopeId, "", HaDeliveryState.Delivered,
                null, Now, Guid.NewGuid().ToString("N"), "1", SignedResultJson: "fixture", Replicated: false));
        await observer.SaveAsync(state);
        Validate(await Read(), null);
        var pending = store.Current;
        for (int i = 0; i < count; i++)
            state.RecipientResultOutbox[i] = state.RecipientResultOutbox[i] with
            {
                Replicated = true, SignedResultJson = i % 2 == 0 ? null : "fixture",
                Outcome = i % 2 == 0 ? HaDeliveryState.Delivered : HaDeliveryState.Rejected,
            };
        await observer.SaveAsync(state);
        Validate(await Read(), null);
        state = MemoryStore.Copy(pending);
        for (int i = 0; i < count; i++)
            state.RecipientResultOutbox[i] = state.RecipientResultOutbox[i] with { Replicated = true };
        await observer.SaveAsync(state);
        long replicated = Tick;
        await observer.SaveAsync(state);
        var confirmed = store.Current;
        var rows = await Read();
        int ackCount = Validate(rows, replicated);
        store.Current = pending;
        Validate(await Read(), null);
        store.Current = confirmed;
        if (extended)
        {
            var first = state.Messages[2];
            foreach (var bad in new[] { first with { Text = "LABOTHER" },
                         first with { LogicalMessageId = "bad" }, first with { Direction = MessageDirection.System } })
            {
                store.Current = MemoryStore.Copy(confirmed);
                store.Current.Messages[2] = bad;
                try { await Read(); throw new InvalidOperationException(); }
                catch (InvalidDataException) { }
            }
            store.Current = confirmed;
        }
        SessionId = Guid.NewGuid().ToString("N");
        observer = new Observation(store);
        await observer.LoadAsync();
        int stale = Validate(await Read(), null, afterRestart: true);
        // Explicitly challenge the old null-only result presence check.
        store.Current = new();
        observer = new Observation(store);
        await observer.LoadAsync();
        var blank = MemoryStore.Copy(confirmed);
        for (int i = 0; i < count; i++)
            blank.RecipientResultOutbox[i] = blank.RecipientResultOutbox[i] with
                { SignedResultJson = i % 2 == 0 ? "" : " " };
        await observer.SaveAsync(blank);
        int falseFlags = (await Read()).Count(r => r.GetProperty("ack_replicated").GetBoolean());
        Require(falseFlags == (extended ? 0 : count));
        if (extended)
            Require(blank.RecipientResultOutbox.All(r => observer.Received(r.EnvelopeId)?.Ack == null));
        return new { count, mirrors, persisted_rows = rows.Count(r =>
                expected.ContainsKey(r.GetProperty("envelope_id").GetString()!)),
            replicated_rows = rows.Count(r => r.GetProperty("ack_replicated").GetBoolean()),
            stored_timestamp_count = savedCount, replicated_timestamp_count = ackCount,
            restart_fabricated = stale, blank_result_flags = falseFlags };
    }

    public static async Task Main(string[] args)
    {
        bool extended = args.Single() == "candidate";
        var results = new List<object>();
        foreach (var (count, mirrors) in new[] { (100, 0), (101, 1), (120, 20), (220, 110) })
            results.Add(await Check(count, mirrors, extended));
        Console.WriteLine(JsonSerializer.Serialize(results));
    }
}
