  // Invoked only after the undisturbed N3 recovery interval. A lazily built
  // tile can enter the viewport without being rebuilt. Reuse the ordinary
  // post-frame observer at every step, including for already mounted tiles.
  final historyViewport = ScrollController(keepScrollOffset: false);

  Future<Map<String, Object?>> _sweep() async {
    final view = page._visibleAndroidInboxView();
    final state = page._multiDeviceState;
    final beginning = _clock.probe();
    final before = _inbox.values.where((r) => r['visible_ms'] == null).length;
    final timer = Stopwatch()..start();
    int steps = 0;
    void inspect(Element child) {
      final tile = child.widget;
      if (tile is _AndroidMessageTile) observeTile(child, tile.message);
      child.visitChildren(inspect);
    }
    while (true) {
      if (view == null || !page.mounted || !identical(state, page._multiDeviceState) ||
          view != page._visibleAndroidInboxView() || historyViewport.positions.length != 1 ||
          timer.elapsed > const Duration(seconds: 20)) {
        throw StateError('incomplete viewport traversal');
      }
      await WidgetsBinding.instance.endOfFrame.timeout(const Duration(seconds: 2));
      page.context.visitChildElements(inspect);
      await WidgetsBinding.instance.endOfFrame.timeout(const Duration(seconds: 2));
      if (!_inbox.values.any((r) => r['visible_ms'] == null)) break;
      final pos = historyViewport.position;
      final remaining = pos.extentAfter;
      if (remaining < 1 || pos.viewportDimension < 1) break;
      final stride = pos.viewportDimension * 0.60;
      historyViewport.jumpTo(pos.pixels + (remaining < stride ? remaining : stride));
      steps++;
      await Future<void>.delayed(const Duration(milliseconds: 60));
    }
    return {'before': before, 'steps': steps, 'begin': beginning, 'end': _clock.probe()};
  }

