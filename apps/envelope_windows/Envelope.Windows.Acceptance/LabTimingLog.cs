using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text.Json;
using Envelope.Windows.Core.Diagnostics;

namespace Envelope.Windows.Acceptance;

// Separate from the delivery evidence. Producers only enqueue a numeric
// timing record. Disk writes run outside the dispatcher and the engine gate.
internal sealed class LabTimingLog(string root) : IAsyncDisposable
{
    private readonly record struct Row(string session_id, long at_ms, long elapsed_us, string stage, int request, int status);
    private readonly long _origin = Stopwatch.GetTimestamp();
    private readonly LabTimingFile<Row> _phases = new(Path.Combine(root, "phases.jsonl"));
    private readonly LabTimingFile<VaultSaveTiming> _vault = new(Path.Combine(root, "vault.jsonl"),
        new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower });

    public void Record(string stage, int request = 0, int status = 0) =>
        _phases.Enqueue(new(Program.SessionId, Program.Now, Stopwatch.GetElapsedTime(_origin).Ticks / 10, stage, request, status));

    public void RecordSave(VaultSaveTiming timing) => _vault.Enqueue(timing);

    public async ValueTask DisposeAsync()
    {
        await _vault.DisposeAsync().ConfigureAwait(false);
        await _phases.DisposeAsync().ConfigureAwait(false);
    }
}

// Independent queues prevent a missing or locked vault log from disrupting
// phase collection. Never wait on file output during a storage transaction.
internal sealed class LabTimingFile<T> : IAsyncDisposable
{
    private readonly ConcurrentQueue<T> _pending = new();
    private readonly TaskCompletionSource _stop = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly JsonSerializerOptions? _options;
    private readonly Task _writer;
    private int _failed;

    public LabTimingFile(string path, JsonSerializerOptions? options = null)
    {
        _options = options;
        _writer = Task.Run(() => DrainAsync(path));
    }

    public void Enqueue(T row)
    {
        if (Volatile.Read(ref _failed) != 0) return;
        _pending.Enqueue(row);
    }

    private async Task DrainAsync(string path)
    {
        try
        {
            while (true)
            {
                await Task.WhenAny(_stop.Task, Task.Delay(500)).ConfigureAwait(false);
                var final = _stop.Task.IsCompleted;
                if (!_pending.IsEmpty)
                {
                    var batch = new List<string>();
                    while (_pending.TryDequeue(out var row)) batch.Add(JsonSerializer.Serialize(row, _options));
                    await File.AppendAllLinesAsync(path, batch).ConfigureAwait(false);
                }
                if (final) return;
            }
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            // A failed diagnostic output must not affect a delivery transaction.
            Volatile.Write(ref _failed, 1);
        }
    }

    public async ValueTask DisposeAsync()
    {
        _stop.TrySetResult();
        await _writer.ConfigureAwait(false);
    }
}
