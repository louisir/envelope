using System.Collections.Concurrent;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Acceptance;

// Observe the completion of the actual encrypted save. UI refresh runs later
// on the dispatcher. A mirror has an outgoing direction but a recipient result.
internal sealed class Observation(IClientStateStore durable, LabTimingLog? timing = null) : IClientStateStore
{
    internal sealed record Entry(string Text, string LogicalId, string EnvelopeId, string Direction, Program.Stamp Stored,
        Dictionary<string, string>? Targets, Program.Stamp? Ack = null);
    private readonly ConcurrentDictionary<string, Entry> _entries = new();
    private readonly ConcurrentQueue<string> _acknowledged = new();
    private readonly HashSet<string> _preexisting = [];
    private ConcurrentQueue<object>? _timings;

    public void BeginSend() => Interlocked.Exchange(ref _timings, new ConcurrentQueue<object>());
    public object[] FinishSend() => Interlocked.Exchange(ref _timings, null)?.ToArray() ?? [];
    public void RecordPhase(string stage) =>
        Volatile.Read(ref _timings)?.Enqueue(new { stage, at_ms = Program.Now });

    public static bool IsTestMessage(string text) =>
        text.StartsWith("LAB", StringComparison.Ordinal) && text.Length <= 4096 && text == text.Trim() &&
        !text.Any(char.IsControl);

    public Entry? Received(string envelopeId) =>
        _entries.TryGetValue(envelopeId, out var entry) && entry.Targets is null ? entry : null;

    public string? TakeAcknowledged() => _acknowledged.TryDequeue(out var id) ? id : null;

    public HashSet<string> SentBeforeClick() =>
        _entries.Values.Where(entry => entry.Targets is not null).Select(entry => entry.EnvelopeId).ToHashSet();

    public Entry? SentSince(string text, HashSet<string> before) =>
        _entries.Values.SingleOrDefault(entry => entry.Targets is not null && !before.Contains(entry.EnvelopeId) && entry.Text == text);

    // Read back the authenticated storage slot, without marking current rows
    // as pre-existing or generating synthetic delivery timestamps.
    public async Task<object> InspectAsync(string id, IWindowsSecureStore vault)
    {
        // One authenticated slot read supplies both the original inspection
        // and the numeric profile. Do not read a second, possibly newer state.
        var snapshot = await vault.LoadStateAsync<InspectSnapshot>(SecureStateSlots.WindowsClientState)
            .ConfigureAwait(false) ?? throw new InvalidDataException();
        var state = snapshot.State;
        var messages = state.Messages.Where(message => !message.IsHidden &&
            message.LogicalMessageId is not null && IsTestMessage(message.Text)).ToArray();
        var confirmed = state.RecipientResultOutbox.Where(item => item.Replicated &&
            item.Outcome == HaDeliveryState.Delivered && item.SignedResultJson is not null)
            .Select(item => item.EnvelopeId).ToHashSet();
        var rows = messages.Select(message => new
        {
            text = message.Text, envelope_id = message.EnvelopeId,
            logical_message_id = RawId(message.LogicalMessageId!),
            direction = message.Direction == MessageDirection.Incoming ? "incoming" : "outgoing",
            preexisting = _preexisting.Contains(message.EnvelopeId),
            ack_replicated = confirmed.Contains(message.EnvelopeId),
        }).ToArray();
        return new
        {
            ok = true, id, session_id = Program.SessionId, now_ms = Program.Now, message_count = rows.Length,
            preexisting_count = rows.Count(row => row.preexisting),
            duplicate_envelopes = rows.Length - rows.Select(row => row.envelope_id).Distinct().Count(),
            duplicate_logical_messages = messages.Length - messages.Select(message => message.LogicalMessageId).Distinct().Count(),
            messages = rows,
            size_profile = snapshot.Profile,
        };
    }

    private static string RawId(string id) => id[(id.IndexOf(':') + 1)..];

    public async Task<WindowsClientState> LoadAsync(CancellationToken cancellationToken = default)
    {
        var state = await durable.LoadAsync(cancellationToken).ConfigureAwait(false);
        foreach (var message in state.Messages) _preexisting.Add(message.EnvelopeId);
        return state;
    }

    public async Task SaveAsync(WindowsClientState state, CancellationToken cancellationToken = default)
    {
        timing?.Record("save_start");
        var start = Program.Now;
        await durable.SaveAsync(state, cancellationToken).ConfigureAwait(false);
        var time = Program.SampleTime();
        timing?.Record("save_done");
        Volatile.Read(ref _timings)?.Enqueue(new { stage = "save", start_ms = start, at_ms = time.WallMs });
        foreach (var message in state.Messages)
        {
            if (message.IsHidden || message.LogicalMessageId is not { } id ||
                _preexisting.Contains(message.EnvelopeId) || _entries.ContainsKey(message.EnvelopeId) ||
                !IsTestMessage(message.Text)) continue;
            var targets = state.PendingEnvelopes.Where(e => e.LogicalMessageId == id)
                .ToDictionary(e => e.RecipientKeyId, e => e.EnvelopeId);
            _entries[message.EnvelopeId] = new(message.Text, RawId(id), message.EnvelopeId,
                message.Direction == MessageDirection.Incoming ? "incoming" : "outgoing",
                time, targets.Count == 0 ? null : targets);
        }
        foreach (var result in state.RecipientResultOutbox)
        {
            if (!result.Replicated || result.Outcome != HaDeliveryState.Delivered || result.SignedResultJson is null) continue;
            if (_entries.TryGetValue(result.EnvelopeId, out var entry) && entry.Targets is null && entry.Ack is null &&
                _entries.TryUpdate(result.EnvelopeId, entry with { Ack = time }, entry))
                _acknowledged.Enqueue(result.EnvelopeId);
        }
    }

    public Task ClearAsync(CancellationToken cancellationToken = default) => throw new NotSupportedException();
}
