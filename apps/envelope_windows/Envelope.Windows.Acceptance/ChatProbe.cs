using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Envelope.Windows.Models;
using Envelope.Windows.Services;
using Envelope.Windows.ViewModels;
using Envelope.Windows.Views;

namespace Envelope.Windows.Acceptance;

// There is deliberately no Window, HwndSource, App startup, tray, clipboard,
// input injection, shell integration, or file dialog in this host.
internal sealed class ChatProbe
{
    private readonly MainWindowViewModel _model;
    private readonly ChatPage _page;
    private readonly TextBox _composer;
    private readonly ListBox _list;
    private readonly Button _send;
    private readonly Observation _records;
    private readonly string _peer;
    private readonly HashSet<string> _reported = [];
    private readonly Dictionary<string, Program.Stamp> _firstVisible = [];
    private readonly RenderTargetBitmap _surface = new(1040, 760, 96, 96, PixelFormats.Pbgra32);
    private readonly RenderTargetBitmap _buttonSurface = new(256, 96, 96, 96, PixelFormats.Pbgra32);
    private readonly int[] _buttonPixels = new int[256 * 96];
#if VERIFY_OFFSCREEN
    internal event Action? ReceivedRendered;
#endif

    public ChatProbe(EnvelopeUiService workspace, Observation records, string peer)
    {
        _records = records;
        _peer = peer;
        _model = new(workspace, LocalizationService.Current, ThemeService.Current);
        _page = new ChatPage { DataContext = _model.Chat, Width = 1040, Height = 760 };
        _composer = (TextBox)_page.FindName("Composer");
        _list = (ListBox)_page.FindName("MessageList");
        Render();
        _send = Children<Button>(_page).Single(button => ReferenceEquals(button.Command, _model.Chat.SendCommand));
        _model.SnapshotApplied += (_, _) => ObserveInbox();
    }

    public async Task InitializeAsync()
    {
        await _model.InitializeAsync();
        _model.Chat.SelectConversation(_peer);
        await Dispatcher.Yield(DispatcherPriority.Background);
        Render();
        if (_model.Chat.SelectedConversation?.Id != _peer || !_composer.IsEnabled)
            throw new InvalidOperationException("peer_missing");
        ObserveInbox();
    }

    private static IEnumerable<T> Children<T>(DependencyObject parent) where T : DependencyObject
    {
        for (var index = 0; index < VisualTreeHelper.GetChildrenCount(parent); index++)
        {
            var child = VisualTreeHelper.GetChild(parent, index);
            if (child is T match) yield return match;
            foreach (var nested in Children<T>(child)) yield return nested;
        }
    }

    private void Layout()
    {
        _page.Measure(new Size(1040, 760));
        _page.Arrange(new Rect(0, 0, 1040, 760));
        _page.UpdateLayout();
    }

    private void Render()
    {
        Layout();
        _surface.Clear();
        _surface.Render(_page);
    }

    private bool RenderButton()
    {
        Layout();
        if (_send.RenderSize.Width is <= 0 or > 256 || _send.RenderSize.Height is <= 0 or > 96) return false;
        _buttonSurface.Clear();
        var drawing = new DrawingVisual();
        using (var dc = drawing.RenderOpen())
            dc.DrawRectangle(new VisualBrush(_send), null, new Rect(_send.RenderSize));
        _buttonSurface.Render(drawing);
        _buttonSurface.CopyPixels(_buttonPixels, 256 * 4, 0);
        return Array.Exists(_buttonPixels, pixel => (pixel >> 24) != 0);
    }

    private void ReportReceipt(string id, bool final)
    {
        if (!_firstVisible.TryGetValue(id, out var visible) || _records.Received(id) is not { } entry) return;
        if (!final && !entry.Ack.HasValue) return;
        Program.Event(new
        {
            type = "receive", session_id = Program.SessionId, text = entry.Text, logical_message_id = entry.LogicalId, envelope_id = entry.EnvelopeId,
            direction = entry.Direction, stored_ms = entry.Stored.WallMs, visible_ms = visible.WallMs, ack_ms = entry.Ack?.WallMs,
            mono_session = Program.SessionId, stored_mono_ms = entry.Stored.MonoMs,
            visible_mono_ms = visible.MonoMs, ack_mono_ms = entry.Ack?.MonoMs,
            surface = "wpf_offscreen",
        });
        _firstVisible.Remove(id);
        _reported.Add(id);
    }

    // The encrypted store supplies timestamps across threads. Keep event file
    // writes and deduplication on the dispatcher even for off-screen old rows.
    public void PublishAcknowledged()
    {
        while (_records.TakeAcknowledged() is { } id) ReportReceipt(id, final: false);
    }

    public void FlushReceipts()
    {
        foreach (var id in _firstVisible.Keys.ToArray()) ReportReceipt(id, final: true);
    }

    private void ObserveInbox()
    {
        PublishAcknowledged();
        if (_model.Chat.SelectedConversation?.Id != _peer) return;
        foreach (var item in _model.Chat.Messages.ToArray())
        {
            if (_reported.Contains(item.Id) || _records.Received(item.Id) is not { } entry) continue;
            if (_firstVisible.ContainsKey(item.Id))
            {
                ReportReceipt(item.Id, final: false);
                continue;
            }
            Layout();
            // A detached ListBox does not receive a Loaded event or process
            // deferred BringIntoView requests. Drive its real items panel.
            var panel = Children<VirtualizingStackPanel>(_list).FirstOrDefault();
            if (panel is not null)
            {
                panel.SetVerticalOffset(_list.Items.IndexOf(item));
                for (DependencyObject? parent = panel; parent is UIElement visual; parent = VisualTreeHelper.GetParent(visual))
                {
                    visual.InvalidateMeasure();
                    visual.InvalidateArrange();
                }
            }
            Render();
            var container = _list.ItemContainerGenerator.ContainerFromItem(item);
            if (container is null) continue;
            var bubble = Children<TextBlock>(container).FirstOrDefault(v =>
                v.Name == "MessageText" && v.Text == entry.Text && v.ActualHeight > 0 &&
                v.ActualWidth > 0 && v.Visibility == Visibility.Visible);
            if (bubble is null) continue;
            var bounds = bubble.TransformToAncestor(_list).TransformBounds(new Rect(bubble.RenderSize));
            if (!bounds.IntersectsWith(new Rect(_list.RenderSize))) continue;
            var visible = Program.SampleTime();
            _firstVisible.Add(item.Id, visible);
            Program.Event(new
            {
                type = "visible", session_id = Program.SessionId, text = entry.Text, logical_message_id = entry.LogicalId,
                envelope_id = entry.EnvelopeId, direction = entry.Direction, stored_ms = entry.Stored.WallMs, visible_ms = visible.WallMs,
                mono_session = Program.SessionId, stored_mono_ms = entry.Stored.MonoMs, visible_mono_ms = visible.MonoMs,
                surface = "wpf_offscreen",
            });
#if VERIFY_OFFSCREEN
            ReceivedRendered?.Invoke();
#endif
            ReportReceipt(item.Id, final: false);
        }
    }

    public async Task<object> SendAsync(string id, string text, string peer)
    {
        if (peer != _peer || !Observation.IsTestMessage(text) ||
            _model.Chat.SelectedConversation?.Id != peer) throw new InvalidDataException("invalid_send");
        var before = _records.SentBeforeClick();
        _composer.SetCurrentValue(TextBox.TextProperty, text);
        _composer.GetBindingExpression(TextBox.TextProperty)!.UpdateSource();
        Render();
        if (!RenderButton() || !_send.IsEnabled || !_send.Command.CanExecute(null) || _model.Chat.MessageText != text)
            throw new InvalidOperationException("composer_unready");
        _records.BeginSend();
        var click = Program.SampleTime();
        _send.Command.Execute(null);
        await Dispatcher.Yield(DispatcherPriority.Render);
        Program.Stamp? feedback = RenderButton() && _model.Chat.SendCommand.IsRunning &&
            Equals(_send.Content, Application.Current.FindResource("Chat.Sending")) ? Program.SampleTime() : null;
        while (_model.Chat.SendCommand.IsRunning) await Task.Delay(5);
        var stages = _records.FinishSend();
        if (_records.SentSince(text, before) is not { } entry) throw new InvalidOperationException("not_queued");
        var response = new
        {
            ok = _model.Chat.MessageText.Length == 0, id, session_id = Program.SessionId, type = "send", text, logical_message_id = entry.LogicalId,
            click_ms = click.WallMs, feedback_ms = feedback?.WallMs, queued_ms = entry.Stored.WallMs, envelope_ids = entry.Targets,
            mono_session = Program.SessionId, click_mono_ms = click.MonoMs,
            feedback_mono_ms = feedback?.MonoMs, queued_mono_ms = entry.Stored.MonoMs,
            feedback_surface = "wpf_offscreen_button",
            stages,
            surface = "wpf_offscreen",
        };
        Program.Event(response);
        return response;
    }
}
