using System.Buffers;
using System.Security.Cryptography;

namespace Envelope.Windows.Core.Security;

// Short-lived scratch for one save only. Never retain a state or key between
// saves. Clear the entire rental, including any uncommitted JSON writer bytes
// left behind when a property getter or converter throws.
internal sealed class VaultBuffer(int capacity, ArrayPool<byte> pool) : IBufferWriter<byte>, IDisposable
{
    public VaultBuffer(int capacity) : this(capacity, ArrayPool<byte>.Shared) { }

    // Shared ArrayPool keeps a large buffer per thread and size bucket.
    // File transfers cross many continuations. Do not strand hundreds of
    // MiB on each thread after the save. Custom pools retain their contract.
    private const int SharedLimit = 16 * 1024 * 1024;
    private static byte[] Rent(ArrayPool<byte> source, int size, bool grow = false)
    {
        if (source != ArrayPool<byte>.Shared || size <= SharedLimit) return source.Rent(size);
        if (grow && size <= 1 << 30)
            size = (int)System.Numerics.BitOperations.RoundUpToPowerOf2((uint)size);
        return GC.AllocateUninitializedArray<byte>(size);
    }

    private byte[]? _bytes = Rent(pool, capacity);
    private int _written;

    public ReadOnlyMemory<byte> WrittenMemory => Bytes.AsMemory(0, _written);
    private byte[] Bytes => _bytes ?? throw new ObjectDisposedException(nameof(VaultBuffer));

    public void Advance(int count)
    {
        if ((uint)count > Bytes.Length - _written) throw new ArgumentOutOfRangeException(nameof(count));
        _written += count;
    }

    public Span<byte> GetSpan(int sizeHint = 0) => GetMemory(sizeHint).Span;

    public void Reset(int capacity)
    {
        var old = Bytes;
        _written = 0;
        if (old.Length >= capacity) CryptographicOperations.ZeroMemory(old);
        else
        {
            _bytes = Rent(pool, capacity);
            Release(old);
        }
    }

    public Memory<byte> GetMemory(int sizeHint = 0)
    {
        ArgumentOutOfRangeException.ThrowIfNegative(sizeHint);
        var old = Bytes;
        var needed = checked(_written + Math.Max(sizeHint, 1));
        if (needed > old.Length)
        {
            var next = Rent(pool, needed, grow: true);
            old.AsSpan(0, _written).CopyTo(next);
            _bytes = next;
            Release(old);
        }
        return Bytes.AsMemory(_written);
    }

    public void Dispose()
    {
        if (_bytes is not { } bytes) return;
        _bytes = null;
        Release(bytes);
    }

    private void Release(byte[] bytes)
    {
        // Return(clearArray: true) only guarantees clearing if retained.
        CryptographicOperations.ZeroMemory(bytes);
        if (pool != ArrayPool<byte>.Shared || bytes.Length <= SharedLimit) pool.Return(bytes);
    }
}
