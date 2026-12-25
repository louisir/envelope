import 'android_chat_store.dart';

typedef AndroidInboxThread = ({String account, String device, String peer});

/// A temporary allowance for an open direct chat. The manual paging limit
/// lives separately. One drain may span several pulls, but only an exact
/// continuation of the persisted mailbox cursor can carry its count forward.
final class AndroidInboxWindow {
  AndroidInboxWindow({required this.pageSize}) : assert(pageSize > 0);

  final int pageSize;
  static const _maxPages = 4;
  AndroidInboxThread? _owner;
  String? _nextCursor;
  bool _receiving = false;
  int _count = 0;
  int _limit = 0;
  int _selectedPageSize = 0;
  int _arrivalsDuringSelection = 0;

  void reset({bool keepSelection = false}) {
    if (!keepSelection || _selectedPageSize == 0) {
      _owner = null;
      clearSelection();
    }
    _nextCursor = null;
    _receiving = false;
    _count = 0;
    _limit = 0;
  }

  // Keep the rows loaded at the user's last explicit selection. A new
  // arrival can otherwise evict the oldest selected row via SQL LIMIT.
  // Never base this allowance on successive refreshes of the enlarged page.
  void select(AndroidInboxThread? active, int loaded) {
    if (active == null) return;
    if (_owner != active) reset();
    _owner = active;
    // Multiple taps (or Select All) can race the final page refresh. The
    // rendered list can still predate commits counted above its original size.
    // Rebase only on a strictly larger user-selected page. Equal or older
    // snapshots must neither lose in-flight arrivals nor replenish the cap.
    if (loaded <= _selectedPageSize + _arrivalsDuringSelection) return;
    _selectedPageSize = loaded;
    _arrivalsDuringSelection = 0;
  }

  void clearSelection() {
    _selectedPageSize = 0;
    _arrivalsDuringSelection = 0;
  }

  void begin({
    required bool automatic,
    required AndroidInboxThread? active,
    required String? cursor,
  }) {
    if (active != null && active != _owner) reset();
    _receiving = automatic && active != null;
    if (!_receiving || cursor == null || cursor != _nextCursor) _count = 0;
    _nextCursor = null;
    if (_receiving) _owner = active;
  }

  /// Only call after the business transaction. A missing chat record means
  /// that this was a directory/contact event, not a message in the list.
  void committed({
    required AndroidInboxThread? active,
    required AndroidMessageRecord? message,
    required bool duplicate,
  }) {
    if (!_receiving) return;
    if (active == null || active != _owner) {
      _receiving = false;
      return;
    }
    if (duplicate || message == null || message.peerKeyId != active.peer) {
      return;
    }
    final accounts = [active.account, active.peer]..sort();
    if (message.conversationId != 'account:${accounts.join(':')}') return;
    if (_selectedPageSize > 0) {
      if (_arrivalsDuringSelection < pageSize * _maxPages) {
        _arrivalsDuringSelection++;
      }
      return;
    }
    if (_count >= pageSize * _maxPages) return;
    _count++;
    if (_count > pageSize && _count > _limit) {
      _limit = ((_count + pageSize - 1) ~/ pageSize) * pageSize;
    }
  }

  void finish(String? nextCursor) {
    _nextCursor = _receiving ? nextCursor : null;
    _receiving = false;
    // Keep the loaded pages on quiet polls and delivery-status refreshes.
    // Only a change of view/identity should discard the expanded window.
  }

  int limitFor({
    required AndroidInboxThread? active,
    required String peer,
    required int manual,
    int selectionSize = 0,
  }) {
    var limit = manual;
    if (active != null && active == _owner && peer == active.peer) {
      if (_limit > limit) limit = _limit;
      final reserved = _selectedPageSize + _arrivalsDuringSelection;
      if (reserved > selectionSize) selectionSize = reserved;
    }
    // Locking resets automatic growth, not an ongoing selection on this peer.
    if (selectionSize > limit) {
      limit = ((selectionSize + pageSize - 1) ~/ pageSize) * pageSize;
    }
    return limit;
  }
}

typedef AndroidInboxView = ({
  String peer,
  int limit,
  AndroidChatStore store,
  int generation,
  String? account,
  String? device,
});

/// The caller exposes no view while backgrounded, locked or changing pages.
/// Read markers belong in show(), guarded by the same check as the UI update.
Future<void> previewAndroidInbox<T>({
  required AndroidInboxView? Function() visible,
  required Future<T> Function(AndroidInboxView view) load,
  required void Function(AndroidInboxView view, T page) show,
}) async {
  final view = visible();
  if (view == null) return;
  final page = await load(view);
  if (visible() == view) show(view, page);
}

/// One instance per sequential inbox drain. A single delivery is displayed
/// immediately and only once. During a burst only the visible page is read
/// between the initial and final complete snapshots.
class AndroidInboxRefresh {
  AndroidInboxRefresh({
    required this.full,
    required this.preview,
    required this.elapsed,
  });

  final Future<void> Function() full;
  final Future<void> Function() preview;
  final Duration Function() elapsed;
  Duration? _lastRefresh;
  bool _dirty = false;

  Future<void> committed() async {
    final last = _lastRefresh;
    if (last == null) {
      await full();
    } else {
      _dirty = true;
      if (elapsed() - last < const Duration(milliseconds: 350)) return;
      await preview();
    }
    _lastRefresh = elapsed();
  }

  Future<void> finish() async {
    if (!_dirty) return;
    await full();
    _dirty = false;
  }
}
