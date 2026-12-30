  Future<void> _renderReady(int total, int count) async {
    final watch = Stopwatch()..start();
    while (watch.elapsed < const Duration(seconds: 20)) {
      await WidgetsBinding.instance.endOfFrame.timeout(const Duration(seconds: 3));
      if (page._androidChatVisible && !page._busy && page._androidMessageCount == total &&
          page._androidChatStore.messages.length == count && page._multiDeviceState?.isBound == true) {
        var ready = false;
        void visit(Element child) {
          final w = child.widget;
          if (w is EditableText && identical(w.controller, page._androidMessageController) && !w.readOnly &&
              child.findRenderObject() is RenderBox && (child.findRenderObject() as RenderBox).hasSize) {
            ready = true;
          }
          child.visitChildren(visit);
        }
        page.context.visitChildElements(visit);
        if (ready) return;
      }
      await Future<void>.delayed(const Duration(milliseconds: 15));
    }
    throw StateError('chat did not become interactive');
  }

  Future<Map<String, Object?>> _bench() async {
    final peer = page._selectedAndroidContactKeyId!;
    final contact = page._androidChatStore.findContact(peer)!;
    await _renderReady(10000, 50);
    page._selectAndroidHomeTab(_AndroidHomeTab.contacts);
    await WidgetsBinding.instance.endOfFrame;
    final watch = Stopwatch()..start();
    page._openAndroidChat(contact);
    await page._refreshAndroidChatStore();
    await _renderReady(10000, 50);
    final openUs = watch.elapsedMicroseconds;
    final first = page._androidChatStore.messages.map((m) => m.envelopeId).toList();
    watch.reset();
    await page._loadEarlierAndroidMessagesForSelectedConversation();
    await _renderReady(10000, 100);
    final pageUs = watch.elapsedMicroseconds;
    final next = page._androidChatStore.messages.map((m) => m.envelopeId).toList();
    if (next.toSet().length != 100 || next.skip(50).join('|') != first.join('|')) {
      throw StateError('wrong page boundary');
    }
    return {'rows':10000,'first':first.length,'second':next.length,'open_us':openUs,
      'page_us':pageUs,'rss':ProcessInfo.currentRss,'session':_clock.probe()['mono_session']};
  }
