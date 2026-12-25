namespace Envelope.Windows.Models;

// A new instance is created for every identity transition. In-flight sends keep
// their original instance and cannot clear the next session's draft.
internal sealed class ChatDrafts(string? sessionKeyId)
{
    private readonly Dictionary<string, string> _values = new(StringComparer.Ordinal);

    public string? SessionKeyId { get; } = sessionKeyId;

    public string Read(string conversationId) => _values.GetValueOrDefault(conversationId, string.Empty);

    public void Save(string conversationId, string text)
    {
        if (text.Length == 0) _values.Remove(conversationId);
        else _values[conversationId] = text;
    }

    public void ClearSent(string conversationId, string submittedText)
    {
        if (Read(conversationId) == submittedText) _values.Remove(conversationId);
    }
}
