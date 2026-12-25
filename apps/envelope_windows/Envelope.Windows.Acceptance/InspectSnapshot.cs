using System.Text.Json;
using System.Text.Json.Serialization;
using Envelope.Windows.Core.Domain;

namespace Envelope.Windows.Acceptance;

// Inspect only. The existing vault authenticates the entire slot and wipes
// the plaintext in its finally block. Two cursors share that same input.
// Never construct a second JSON document, a string of JSON, or a new key.
[JsonConverter(typeof(InspectSnapshot.Reader))]
internal sealed record InspectSnapshot(WindowsClientState State, object Profile)
{
    public sealed class Reader : JsonConverter<InspectSnapshot>
    {
        public override InspectSnapshot Read(ref Utf8JsonReader reader, Type type, JsonSerializerOptions options)
        {
            var cursor = reader;
            var state = JsonSerializer.Deserialize<WindowsClientState>(ref reader, options) ?? throw new JsonException();
            state.Validate();
            var profile = new Sizes(state).Measure(ref cursor, reader.BytesConsumed);
            return new(state, profile);
        }

        public override void Write(Utf8JsonWriter writer, InspectSnapshot value, JsonSerializerOptions options) =>
            throw new NotSupportedException();
    }

    private enum Area { Root, Account, Message, Pending, Ha, Outbox }

    private sealed class Counter
    {
        public long Count;
        public long Bytes;
        public void Add(long length)
        {
            Count++;
            Bytes += length;
        }
    }

    private sealed class Sizes(WindowsClientState state)
    {
        private readonly Counter _messages = new(), _pending = new(), _outbox = new(), _applied = new();
        private readonly Counter _messageCipher = new(), _messageResults = new(), _pendingCipher = new();
        private readonly Counter _contact = new(), _commit = new(), _result = new(), _expiry = new(), _signed = new();
        private readonly Counter _sharedCipher = new(), _repeatContact = new();
        // References to existing strings only. These sets never leave the scan.
        private readonly HashSet<string> _messagePayloads = new(StringComparer.Ordinal);
        private readonly HashSet<string> _contacts = new(StringComparer.Ordinal);

        public object Measure(ref Utf8JsonReader cursor, long end)
        {
            foreach (var message in state.Messages)
                if (!string.IsNullOrEmpty(message.OpaqueEnvelopeBase64)) _messagePayloads.Add(message.OpaqueEnvelopeBase64);
            var start = cursor.TokenStartIndex;
            Object(ref cursor, Area.Root);
            var selected = _messages.Bytes + _pending.Bytes + _outbox.Bytes + _applied.Bytes;
            if (cursor.BytesConsumed != end || end - start < selected ||
                _messages.Count != state.Messages.Count || _pending.Count != state.PendingEnvelopes.Count ||
                _outbox.Count != state.RecipientResultOutbox.Count ||
                _applied.Count != (state.MultiDeviceAccount?.AppliedEvents.Count ?? 0))
                throw new JsonException();

            // Only the four containers are additive. Nested counters measure
            // nonempty JSON string tokens including quotes and original escapes.
            // The two overlap counters are subsets of pending values.
            return new
            {
                profile_version = 1, nested_in_parent = 1, plaintext_bytes = end - start, profiled_bytes = selected,
                messages_count = _messages.Count, messages_bytes = _messages.Bytes,
                pending_envelopes_count = _pending.Count, pending_envelopes_bytes = _pending.Bytes,
                recipient_result_outbox_count = _outbox.Count, recipient_result_outbox_bytes = _outbox.Bytes,
                applied_events_count = _applied.Count, applied_events_bytes = _applied.Bytes,
                message_ciphertext_count = _messageCipher.Count, message_ciphertext_bytes = _messageCipher.Bytes,
                message_verified_results_count = _messageResults.Count, message_verified_results_bytes = _messageResults.Bytes,
                pending_ciphertext_count = _pendingCipher.Count, pending_ciphertext_bytes = _pendingCipher.Bytes,
                pending_contact_count = _contact.Count, pending_contact_bytes = _contact.Bytes,
                pending_commit_receipt_count = _commit.Count, pending_commit_receipt_bytes = _commit.Bytes,
                pending_recipient_result_count = _result.Count, pending_recipient_result_bytes = _result.Bytes,
                pending_expiry_receipt_count = _expiry.Count, pending_expiry_receipt_bytes = _expiry.Bytes,
                outbox_signed_result_count = _signed.Count, outbox_signed_result_bytes = _signed.Bytes,
                pending_ciphertext_in_messages_count = _sharedCipher.Count, pending_ciphertext_in_messages_bytes = _sharedCipher.Bytes,
                pending_repeated_contact_count = _repeatContact.Count, pending_repeated_contact_bytes = _repeatContact.Bytes,
            };
        }

        private void Array(ref Utf8JsonReader r, Area area, Counter counter)
        {
            if (r.TokenType != JsonTokenType.StartArray || counter.Bytes != 0) throw new JsonException();
            var start = r.TokenStartIndex;
            while (r.Read() && r.TokenType != JsonTokenType.EndArray)
            {
                Object(ref r, area, checked((int)counter.Count));
                counter.Count++;
            }
            if (r.TokenType != JsonTokenType.EndArray) throw new JsonException();
            counter.Bytes = r.BytesConsumed - start;
        }

        private void Applied(ref Utf8JsonReader r)
        {
            if (r.TokenType != JsonTokenType.StartObject || _applied.Bytes != 0) throw new JsonException();
            var start = r.TokenStartIndex;
            while (r.Read() && r.TokenType == JsonTokenType.PropertyName)
            {
                if (!r.Read()) throw new JsonException();
                r.Skip();
                _applied.Count++;
            }
            if (r.TokenType != JsonTokenType.EndObject) throw new JsonException();
            _applied.Bytes = r.BytesConsumed - start;
        }

        private void Object(ref Utf8JsonReader r, Area area, int index = 0)
        {
            if (r.TokenType != JsonTokenType.StartObject) throw new JsonException();
            while (r.Read() && r.TokenType == JsonTokenType.PropertyName)
            {
                var name = r;
                if (!r.Read()) throw new JsonException();
                if (r.TokenType == JsonTokenType.Null) continue;
                if (area == Area.Root)
                {
                    if (name.ValueTextEquals("messages"u8)) Array(ref r, Area.Message, _messages);
                    else if (name.ValueTextEquals("pendingEnvelopes"u8)) Array(ref r, Area.Pending, _pending);
                    else if (name.ValueTextEquals("recipientResultOutbox"u8)) Array(ref r, Area.Outbox, _outbox);
                    else if (name.ValueTextEquals("multiDeviceAccount"u8)) Object(ref r, Area.Account);
                    else r.Skip();
                }
                else if (area == Area.Account && name.ValueTextEquals("appliedEvents"u8)) Applied(ref r);
                else if (area == Area.Pending && name.ValueTextEquals("ha"u8)) Object(ref r, Area.Ha);
                else if (r.TokenType != JsonTokenType.String) r.Skip();
                else if (area is Area.Message or Area.Pending or Area.Ha or Area.Outbox)
                {
                    var bytes = r.BytesConsumed - r.TokenStartIndex;
                    if (bytes <= 2) continue;
                    if (area == Area.Message)
                    {
                        if (name.ValueTextEquals("opaqueEnvelopeBase64"u8)) _messageCipher.Add(bytes);
                        else if (name.ValueTextEquals("verifiedRecipientResultJson"u8)) _messageResults.Add(bytes);
                    }
                    else if (area == Area.Pending)
                    {
                        var pending = state.PendingEnvelopes[index];
                        if (name.ValueTextEquals("envelopeBase64"u8))
                        {
                            _pendingCipher.Add(bytes);
                            if (_messagePayloads.Contains(pending.EnvelopeBase64)) _sharedCipher.Add(bytes);
                        }
                        else if (name.ValueTextEquals("recipientContactJson"u8))
                        {
                            _contact.Add(bytes);
                            if (pending.RecipientContactJson is { } contact && !_contacts.Add(contact))
                                _repeatContact.Add(bytes);
                        }
                    }
                    else if (area == Area.Ha)
                    {
                        if (name.ValueTextEquals("commitReceiptJson"u8)) _commit.Add(bytes);
                        else if (name.ValueTextEquals("recipientResultJson"u8)) _result.Add(bytes);
                        else if (name.ValueTextEquals("expiryReceiptJson"u8)) _expiry.Add(bytes);
                    }
                    else if (name.ValueTextEquals("signedResultJson"u8)) _signed.Add(bytes);
                }
            }
            if (r.TokenType != JsonTokenType.EndObject) throw new JsonException();
        }
    }
}
