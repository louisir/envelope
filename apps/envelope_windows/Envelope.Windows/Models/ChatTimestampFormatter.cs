using System.Globalization;

namespace Envelope.Windows.Models;

public static class ChatTimestampFormatter
{
    // Match Android chat labels; convert only for display, leaving stored UTC intact.
    public static string Format(DateTimeOffset? timestamp, DateTimeOffset? now = null, TimeZoneInfo? timeZone = null)
    {
        if (timestamp is not { } value || value.ToUnixTimeMilliseconds() <= 0) return "";
        var zone = timeZone ?? TimeZoneInfo.Local;
        var local = TimeZoneInfo.ConvertTime(value, zone);
        var today = TimeZoneInfo.ConvertTime(now ?? DateTimeOffset.Now, zone);
        var format = local.Date == today.Date ? "HH:mm:ss.fff"
            : local.Year == today.Year ? "MM-dd HH:mm:ss.fff" : "yyyy-MM-dd HH:mm:ss.fff";
        return local.ToString(format, CultureInfo.InvariantCulture);
    }
}
