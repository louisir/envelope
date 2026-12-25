using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using Envelope.Windows.Models;

internal static partial class Program
{
    private static void VerifyChatTimestamps(Window window)
    {
        var zone = TimeZoneInfo.CreateCustomTimeZone("Test +08", TimeSpan.FromHours(8), "Test +08", "Test +08");
        var now = new DateTimeOffset(2026, 9, 22, 18, 34, 0, TimeSpan.FromHours(8));
        var utc = new DateTimeOffset(2026, 9, 22, 2, 19, 36, 978, TimeSpan.Zero);
        Check(ChatTimestampFormatter.Format(utc, now, zone) == "10:19:36.978", "UTC message converts to local time and retains milliseconds");
        Check(ChatTimestampFormatter.Format(utc.ToOffset(TimeSpan.FromHours(8)), now, zone) == "10:19:36.978", "already-local message is not shifted twice");
        Check(ChatTimestampFormatter.Format(utc.AddDays(-1), now, zone) == "09-21 10:19:36.978", "earlier date matches Android month-day label");
        Check(ChatTimestampFormatter.Format(utc.AddYears(-1), now, zone) == "2025-09-22 10:19:36.978", "earlier year matches Android full-date label");
        Check(ChatTimestampFormatter.Format(new DateTimeOffset(2026, 9, 21, 16, 0, 0, 7, TimeSpan.Zero), now, zone) == "00:00:00.007", "today is determined after local midnight conversion");
        Check(ChatTimestampFormatter.Format(null, now, zone) == "" && ChatTimestampFormatter.Format(DateTimeOffset.UnixEpoch, now, zone) == "", "missing timestamp stays empty as on Android");
        var culture = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("en-US");
            Check(ChatTimestampFormatter.Format(utc, now, zone) == "10:19:36.978", "English locale retains 24-hour millisecond format");
        }
        finally { CultureInfo.CurrentCulture = culture; }

        var labels = Descendants(window).OfType<TextBlock>().Where(t => t.Name is "MessageTime" or "ConversationTime").ToArray();
        Check(labels.Any(t => t.Name == "MessageTime") && labels.Any(t => t.Name == "ConversationTime"), "both actual chat timestamp templates are rendered");
        foreach (var label in labels)
        {
            var timestamp = label.DataContext switch { MessageUiModel m => (DateTimeOffset?)m.Timestamp, ConversationUiModel c => c.LastActivity, _ => null };
            Check(label.Text == ChatTimestampFormatter.Format(timestamp), "actual XAML uses local millisecond label");
            // Use the same WPF display-mode text measurement as the actual label.
            var measured = new TextBlock { Text = label.Text, FontFamily = label.FontFamily, FontSize = label.FontSize,
                FontStyle = label.FontStyle, FontWeight = label.FontWeight, FontStretch = label.FontStretch, Language = label.Language };
            System.Windows.Media.TextOptions.SetTextFormattingMode(measured, System.Windows.Media.TextOptions.GetTextFormattingMode(label));
            measured.Measure(new Size(double.PositiveInfinity, double.PositiveInfinity));
            var width = measured.DesiredSize.Width;
            Check(label.ActualWidth + 1 >= width, $"millisecond timestamp fits without clipping: {label.Name}, {label.Text}, allocated {label.ActualWidth}, needed {width}");
        }
    }
}
