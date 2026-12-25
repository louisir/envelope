using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.Json.Serialization.Metadata;
using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Security;

namespace Envelope.Windows.Tests;

// Synthetic tests only. Neither the desktop application nor the live lab
// package references this assembly. Never discover a branch from local files:
// opening requires the precise head retained by the external test controller.
internal sealed class LabDeltaStore : IClientStateStore, IDisposable
{
    private const string Format = "lab-delta-1";
    private const string Active = SecureStateSlots.WindowsClientState;
    internal const string History = "lab-history-1";
    private const int MaxRows = 16_384;
    private const int MaxBytes = 32 * 1024 * 1024;
    private static readonly JsonSerializerOptions Web = new(JsonSerializerDefaults.Web);

    // No private device identity, roster credentials or counter state in the
    // immutable history. Only immutable record types may be shared on load.
    private sealed record Baseline(string SchemaVersion, ChatMessageRecord[] Messages,
        PendingEnvelopeRecord[] Pending, HaRecipientResultDescriptor[] Results);
    internal sealed record Witness(string BaselineHash, long Generation, string Nonce, bool Retired);
    // A nonnumeric schemaVersion makes the legacy integer reader reject
    // this slot before it can interpret a partial account as uninitialized.
    private sealed record Snapshot(string SchemaVersion, Witness Head,
        [property: JsonConverter(typeof(HeaderConverter))] WindowsClientState Header,
        Patch<ChatMessageRecord> Messages, Patch<PendingEnvelopeRecord> Pending,
        Patch<HaRecipientResultDescriptor> Results);

    // Keep every current and future metadata property by default. Never edit
    // the engine's collections to prepare the header, even temporarily.
    private sealed class HeaderConverter : JsonConverter<WindowsClientState>
    {
        private static readonly JsonSerializerOptions HeaderOptions = CreateOptions();
        private static JsonSerializerOptions CreateOptions()
        {
            var resolver = new DefaultJsonTypeInfoResolver();
            resolver.Modifiers.Add(type =>
            {
                if (type.Type != typeof(WindowsClientState)) return;
                foreach (var property in type.Properties)
                    if (property.Name is "messages" or "pendingEnvelopes" or "recipientResultOutbox")
                        property.ShouldSerialize = static (_, _) => false;
            });
            return new(Web) { TypeInfoResolver = resolver };
        }

        public override WindowsClientState Read(ref Utf8JsonReader reader, Type type, JsonSerializerOptions options) =>
            JsonSerializer.Deserialize<WindowsClientState>(ref reader, Web) ?? throw new InvalidDataException();
        public override void Write(Utf8JsonWriter writer, WindowsClientState state, JsonSerializerOptions options) =>
            JsonSerializer.Serialize(writer, state, HeaderOptions);
    }

    // Cumulative against a fixed history, never chained against a previous
    // edit. Equality covers the entire record at that exact position.
    private sealed record Patch<T>(int Count, Dictionary<int, T> Edits) where T : class
    {
        public static Patch<T> Capture(T[] baseline, List<T> current)
        {
            Check(current.Count <= MaxRows);
            var edits = new Dictionary<int, T>();
            for (var i = 0; i < current.Count; i++)
            {
                Check(current[i] is not null);
                if (i >= baseline.Length || !EqualityComparer<T>.Default.Equals(baseline[i], current[i]))
                    edits.Add(i, current[i]);
            }
            return new(current.Count, edits);
        }

        public void Restore(T[] baseline, List<T> destination)
        {
            Check(destination.Count == 0 && Count is >= 0 and <= MaxRows &&
                Edits.Count <= Count && Edits.Keys.All(i => i >= 0 && i < Count));
            for (var i = 0; i < Count; i++)
            {
                if (!Edits.TryGetValue(i, out var value))
                {
                    Check(i < baseline.Length);
                    value = baseline[i];
                }
                destination.Add(value ?? throw new InvalidDataException());
            }
        }
    }

    private readonly WindowsSecureStore _vault;
    private readonly FileStream _lease;
    private readonly SemaphoreSlim _gate = new(1, 1);
    private FileStream? _historyLock;
    private Baseline _base = null!;
    internal Witness Current { get; private set; } = null!;
    internal string ActivePath => Slot(Active);
    private string Slot(string name) => Path.Combine(_vault.StoreDirectory, $"state-{name}.vault.json");
    private static void Check(bool allowed)
    {
        if (!allowed) throw new InvalidDataException("Invalid, stale, retired or oversized synthetic branch.");
    }

    private LabDeltaStore(DirectoryInfo scratch, bool create)
    {
        if (create) Check(!scratch.EnumerateFileSystemInfos().Any());
        _vault = new WindowsSecureStore(scratch.FullName);
        _lease = File.Open(Path.Combine(scratch.FullName, "lab-owner.lock"),
            create ? FileMode.CreateNew : FileMode.Open, FileAccess.ReadWrite, FileShare.None);
    }

    // Bound explicitly supplied synthetic fixtures, with no decompression or
    // unbounded replay log. Do not retain a plaintext copy after measuring.
    private static void Bound<T>(T value)
    {
        var bytes = JsonSerializer.SerializeToUtf8Bytes(value, Web);
        try { Check(bytes.Length <= MaxBytes); }
        finally { CryptographicOperations.ZeroMemory(bytes); }
    }

    private async Task<string> PinHistoryAsync()
    {
        _historyLock = File.Open(Slot(History), FileMode.Open, FileAccess.Read, FileShare.Read);
        Check(_historyLock.Length is > 0 and <= MaxBytes * 3 / 2);
        var digest = Convert.ToHexString(SHA256.HashData(_historyLock));
        _base = await _vault.LoadStateAsync<Baseline>(History).ConfigureAwait(false) ?? throw new InvalidDataException();
        Check(_base.SchemaVersion == Format && _base.Messages.Length <= MaxRows &&
            _base.Pending.Length <= MaxRows && _base.Results.Length <= MaxRows);
        return digest;
    }

    internal static async Task<LabDeltaStore> CreateAsync(DirectoryInfo scratch, WindowsClientState seed)
    {
        seed.Validate();
        Check(seed.Messages.Count <= MaxRows && seed.PendingEnvelopes.Count <= MaxRows &&
            seed.RecipientResultOutbox.Count <= MaxRows);
        var branch = new LabDeltaStore(scratch, create: true);
        try
        {
            var history = new Baseline(Format, seed.Messages.ToArray(), seed.PendingEnvelopes.ToArray(),
                seed.RecipientResultOutbox.ToArray());
            Bound(history);
            await branch._vault.SaveStateAsync(History, history).ConfigureAwait(false);
            var hash = await branch.PinHistoryAsync().ConfigureAwait(false);
            await branch.CommitAsync(seed, new(hash, 1, FreshNonce(), false), default).ConfigureAwait(false);
            return branch;
        }
        catch { branch.Dispose(); throw; }
    }

    internal static async Task<LabDeltaStore> OpenAsync(DirectoryInfo scratch, Witness expected)
    {
        var branch = new LabDeltaStore(scratch, create: false);
        try
        {
            Check(expected.Generation > 0 && await branch.PinHistoryAsync().ConfigureAwait(false) == expected.BaselineHash);
            branch.Current = expected;
            _ = await branch.ReadAsync(default).ConfigureAwait(false);
            return branch;
        }
        catch { branch.Dispose(); throw; }
    }

    private static string FreshNonce() => Convert.ToHexString(RandomNumberGenerator.GetBytes(32));

    private async Task<WindowsClientState> ReadAsync(CancellationToken token)
    {
        Check(new FileInfo(ActivePath).Length is > 0 and <= MaxBytes * 3 / 2);
        var data = await _vault.LoadStateAsync<Snapshot>(Active, token).ConfigureAwait(false)
            ?? throw new InvalidDataException();
        Check(data.SchemaVersion == Format && data.Head == Current);
        var state = data.Header;
        data.Messages.Restore(_base.Messages, state.Messages);
        data.Pending.Restore(_base.Pending, state.PendingEnvelopes);
        data.Results.Restore(_base.Results, state.RecipientResultOutbox);
        state.Validate();
        return state;
    }

    private async Task CommitAsync(WindowsClientState state, Witness next, CancellationToken token)
    {
        var snapshot = new Snapshot(Format, next, state,
            Patch<ChatMessageRecord>.Capture(_base.Messages, state.Messages),
            Patch<PendingEnvelopeRecord>.Capture(_base.Pending, state.PendingEnvelopes),
            Patch<HaRecipientResultDescriptor>.Capture(_base.Results, state.RecipientResultOutbox));
        Bound(snapshot);
        // Reuse the original slot AAD, DPAPI key, AES-GCM, random nonce,
        // write-through, forced flush, atomic replacement and failure cleanup.
        await _vault.SaveStateAsync(Active, snapshot, token).ConfigureAwait(false);
        Current = next;
    }

    public async Task<WindowsClientState> LoadAsync(CancellationToken cancellationToken = default)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            Check(!Current.Retired);
            return await ReadAsync(cancellationToken).ConfigureAwait(false);
        }
        finally { _gate.Release(); }
    }

    public async Task SaveAsync(WindowsClientState state, CancellationToken cancellationToken = default)
    {
        await _gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            Check(!Current.Retired);
            state.Validate();
            var previous = await ReadAsync(cancellationToken).ConfigureAwait(false);
            Check(previous.DeviceId == state.DeviceId && previous.Identity == state.Identity &&
                previous.CounterNamespace == state.CounterNamespace && previous.NextMessageCounter <= state.NextMessageCounter &&
                previous.MultiDeviceAccount?.AccountKeyId == state.MultiDeviceAccount?.AccountKeyId);
            foreach (var prior in previous.HaClusterWatermarks)
                Check(state.HaClusterWatermarks.Any(next => next.ClusterId == prior.ClusterId &&
                    HaSequence.Parse(next.ControlGeneration) >= HaSequence.Parse(prior.ControlGeneration) &&
                    HaSequence.Parse(next.ConfigEpoch) >= HaSequence.Parse(prior.ConfigEpoch) &&
                    HaSequence.Parse(next.LeaderTerm) >= HaSequence.Parse(prior.LeaderTerm)));
            if (previous.MultiDeviceAccount is { } account)
                foreach (var (id, version) in account.RosterVersions)
                    Check(state.MultiDeviceAccount!.RosterVersions.TryGetValue(id, out var next) && next >= version);
            await CommitAsync(state, Current with { Generation = checked(Current.Generation + 1), Nonce = FreshNonce() },
                cancellationToken).ConfigureAwait(false);
        }
        finally { _gate.Release(); }
    }

    // Freeze the latest authenticated snapshot before making a conventional
    // full copy. A failed export may be retried from the retired head only.
    internal async Task<WindowsClientState> RetireForExportAsync(CancellationToken token = default)
    {
        await _gate.WaitAsync(token).ConfigureAwait(false);
        try
        {
            var state = await ReadAsync(token).ConfigureAwait(false);
            if (!Current.Retired)
                await CommitAsync(state, Current with { Generation = checked(Current.Generation + 1), Nonce = FreshNonce(), Retired = true },
                    token).ConfigureAwait(false);
            return state;
        }
        finally { _gate.Release(); }
    }

    public Task ClearAsync(CancellationToken cancellationToken = default) => throw new NotSupportedException();
    public void Dispose()
    {
        _historyLock?.Dispose();
        _vault.Dispose();
        _lease.Dispose();
        _gate.Dispose();
    }
}
