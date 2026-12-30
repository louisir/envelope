using System.Diagnostics;
using System.Windows.Threading;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;

namespace Envelope.Windows.Acceptance;

internal static class BenchHistory
{
    // Fill only the test contact with local, already-read historical rows.
    // No receipt, event or credential is manufactured for this workload.
    public static async Task PrepareAsync(IClientStateStore store, Fixture fixture, bool measure)
    {
        var state = await store.LoadAsync();
        var peer = state.Contacts.Single();
        if (fixture.PeerKey != peer.KeyId || fixture.DeviceKey != state.Identity?.KeyId)
            throw new InvalidDataException("wrong device");
        int target = measure ? 10000 : 4900;
        var n = state.Messages.Count;
        if (n == target || (!measure && n >= target)) return;
        if (measure ? n < 4900 || n > target : n != 0)
            throw new InvalidDataException("history size");
        for (var i = n; i < target; i++)
        {
            bool incoming = i % 2 == 0;
            var owner = incoming ? peer.KeyId : fixture.AccountKey;
            var id = $"d6000000{i:x24}";
            state.Messages.Add(new ChatMessageRecord(id, peer.KeyId,
                incoming ? MessageDirection.Incoming : MessageDirection.Outgoing,
                peer.KeyId, peer.DisplayLabel, 1700000000000 + i, (ulong)(i + 1),
                $"历史消息 {i:D5} · 四端分页样本", "",
                incoming ? DeliveryState.Received : DeliveryState.Sent, LogicalMessageId: owner + ":" + id));
        }
        state.Validate();
        await store.SaveAsync(state);
    }
}

internal sealed partial class ChatProbe
{
    public async Task<object> BenchAsync()
    {
        var watch = Stopwatch.StartNew();
        await InitializeAsync();
        var openUs = watch.Elapsed.Ticks / 10;
        var thread = _model.Chat;
        var conversation = thread.SelectedConversation ?? throw new InvalidDataException();
        if (conversation.TotalMessageCount != 10000 || !conversation.HasEarlierMessages ||
            _list.Items.Count != 100 || !_composer.IsEnabled || !RenderButton())
            throw new InvalidDataException("first page");
        var ids = conversation.Messages.Select(x => x.Id).ToArray();
        if (ids.Distinct().Count() != 100 || !thread.LoadEarlierMessagesCommand.CanExecute(null))
            throw new InvalidDataException("page action");
        watch.Restart();
        thread.LoadEarlierMessagesCommand.Execute(null);
        while (thread.LoadEarlierMessagesCommand.IsRunning || thread.SelectedConversation?.Messages.Count != 200)
        {
            if (watch.Elapsed.TotalSeconds > 30) throw new TimeoutException("page load");
            await Task.Delay(5);
        }
        await Dispatcher.Yield(DispatcherPriority.Background);
        Render();
        var pageUs = watch.Elapsed.Ticks / 10;
        var next = thread.SelectedConversation.Messages.Select(x => x.Id).ToArray();
        if (next.Distinct().Count() != 200 || !next.Skip(100).SequenceEqual(ids) ||
            _list.Items.Count != 200 || !_composer.IsEnabled) throw new InvalidDataException("page boundary");
        using var proc = Process.GetCurrentProcess();
        return new { ok = true, rows = conversation.TotalMessageCount, first = ids.Length, second = next.Length,
            open_us = openUs, page_us = pageUs, session = Program.SessionId, cpu_ms = proc.TotalProcessorTime.TotalMilliseconds,
            rss = proc.WorkingSet64 };
    }
}
