  // This method is appended only to the private lab14 copy of AndroidDbStore.
  Future<void> seedBenchPeer(AndroidContactRecord peer, int target) async {
    final db = _getDb();
    final n = (await getChatPage(peerKeyId: peer.keyId, limit: 1)).total;
    if (n == target || (target == 4900 && n > target)) return;
    if ((target == 4900 && n != 0) || (target == 10000 && (n < 4900 || n > target))) {
      throw StateError('unexpected history size');
    }
    await db.transaction((txn) async {
      for (int start = n; start < target; start += 250) {
        final batch = txn.batch();
        for (var i = start; i < start + 250 && i < target; i++) {
          final incoming = i.isEven;
          final id = 'd6000000${i.toRadixString(16).padLeft(24,'0')}';
          final row = AndroidMessageRecord(
            envelopeId:id, peerKeyId:peer.keyId, peerDisplayName:peer.displayName,
            conversationId:'direct-${peer.keyId}', direction:incoming ? 'incoming' : 'outgoing',
            isRead:true, deliveryStatus:incoming ? AndroidDeliveryStatus.received : AndroidDeliveryStatus.serverMailbox,
            createdAtUnixMs:1700000000000+i, messageCounter:i+1, text:'历史消息 ${i.toString().padLeft(5,'0')} · 四端分页样本',
            opaqueEnvelopeBase64:'',
          );
          batch.insert('messages',row.toJson());
        }
        await batch.commit(noResult:true);
      }
    });
    if ((await getChatPage(peerKeyId:peer.keyId,limit:1)).total != target) throw StateError('history count');
  }
