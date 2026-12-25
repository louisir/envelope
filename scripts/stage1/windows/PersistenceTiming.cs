using Envelope.Windows.Core.Domain;

namespace Envelope.Windows.Acceptance;

// Lab inspection only. The caller has already read the authenticated slot.
// Never read a second state or derive any delivery time from page visibility.
internal static class PersistenceTiming
{
    public static object? ForRow(Observation records, ChatMessageRecord row, bool replicated)
    {
        if (records.Received(row.EnvelopeId) is not { } entry) return null;
        var id = row.LogicalMessageId ?? throw new InvalidDataException();
        var direction = row.Direction switch
        {
            MessageDirection.Incoming => "incoming",
            MessageDirection.Outgoing => "outgoing",
            _ => throw new InvalidDataException()
        };
        if (entry.EnvelopeId != row.EnvelopeId || entry.LogicalId != id[(id.IndexOf(':') + 1)..] ||
            entry.Direction != direction || entry.Text != row.Text)
            throw new InvalidDataException("Lab message binding changed");
        // The observer can advance after the snapshot read. Do not attach a
        // later receipt to an older slot or infer its time from inspection.
        var ack = replicated ? entry.Ack : null;
        if (ack is { } published && published.MonoMs < entry.Stored.MonoMs)
            throw new InvalidDataException("Receipt predates save");
        return new
        {
            mono_session = Program.SessionId,
            stored_ms = entry.Stored.WallMs,
            stored_mono_ms = entry.Stored.MonoMs,
            ack_ms = ack?.WallMs,
            ack_mono_ms = ack?.MonoMs,
        };
    }
}
