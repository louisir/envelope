using System.Diagnostics;

namespace Envelope.Windows.Core.Diagnostics;

// Only allocated by the opt-in acceptance observer. Keep every exported
// property numeric. No slot names, paths, state, exceptions or key material.
internal sealed class VaultSaveTiming
{
    private readonly long _start = Stopwatch.GetTimestamp();
    private long _previous;

    public long StartMs { get; } = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
    public long AtMs { get; private set; }
    public int PlaintextBytes { get; set; }
    public int CiphertextBytes { get; set; }
    public int FileBytes { get; set; }
    public long PrepareUs { get; set; }
    public long SerializeUs { get; set; }
    public long EncryptUs { get; set; }
    public long EncodeUs { get; set; }
    public long OpenUs { get; set; }
    public long WriteUs { get; set; }
    public long DrainUs { get; set; }
    public long FlushUs { get; set; }
    public long CloseUs { get; set; }
    public long ReplaceUs { get; set; }
    public long CleanupUs { get; private set; }
    public long TotalUs { get; private set; }

    internal long Mark()
    {
        var elapsed = Stopwatch.GetElapsedTime(_start).Ticks / 10;
        var delta = elapsed - _previous;
        _previous = elapsed;
        return delta;
    }

    internal void Complete()
    {
        CleanupUs = Mark();
        TotalUs = _previous;
        AtMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
    }
}
