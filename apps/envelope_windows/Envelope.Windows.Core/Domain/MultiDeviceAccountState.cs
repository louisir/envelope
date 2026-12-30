using Envelope.Windows.Core.Models;

namespace Envelope.Windows.Core.Domain;

/// <summary>Stored inside the authenticated client-state slot. Root secrets are
/// present only on the account's recovery device; linked devices keep their own key.</summary>
public sealed class MultiDeviceAccountState
{
    public string AccountContactJson { get; set; } = "";
    public string AccountKeyId { get; set; } = "";
    public string AccountDisplayName { get; set; } = "";
    public string? RootIdentityJson { get; set; }
    public string OwnRosterJson { get; set; } = "";
    public string OwnRosterObjectVersion { get; set; } = "0";
    public bool RosterPublished { get; set; }
    public string? RosterPublicationOperationId { get; set; }
    public bool ContactSyncDirty { get; set; }
    public HashSet<string> PendingReadIds { get; init; } = new(StringComparer.Ordinal);
    public HashSet<string> EarlyReadIds { get; init; } = new(StringComparer.Ordinal);
    public Dictionary<string, string> PeerRosters { get; init; } = new(StringComparer.Ordinal);
    public Dictionary<string, ulong> RosterVersions { get; init; } = new(StringComparer.Ordinal);
    public ulong ContactClock { get; set; }
    public Dictionary<string, MultiDeviceContactStamp> ContactStamps { get; init; } = new(StringComparer.Ordinal);
    public Dictionary<string, StoredContact> ContactTombstones { get; init; } = new(StringComparer.Ordinal);
    public Dictionary<string, string> AppliedEvents { get; init; } = new(StringComparer.Ordinal);
    public Dictionary<string, Dictionary<int, string>> FileParts { get; init; } = new(StringComparer.Ordinal);
    public Dictionary<string, string> FileHeaders { get; init; } = new(StringComparer.Ordinal);
}

public sealed record PendingDeviceLinkState(
    string DeviceIdentityJson,
    string DeviceRequestJson,
    string DeviceId);

public sealed record MultiDeviceContactStamp(ulong Revision, string AuthorDeviceId);

// A retry can reuse the exact device and publication operation after a lost
// response. The management secret is supplied again via the recovery phrase.
public sealed record PendingAccountRecovery(
    string AccountKeyId,
    string DeviceId,
    SecureIdentityRecord Device,
    string RosterJson,
    string ExpectedVersion,
    string OperationId);
