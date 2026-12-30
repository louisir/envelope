  int labAbortCount = 0;
  // Only included in the private instrumentation project. Each migration
  // uses a closed, encrypted copy under a fresh lab-only database name.
  Future<Map<String, Object?>> labMigration(int old, String password) async {
    if (old != 11 && old != 13) throw ArgumentError('fixture');
    final conn = _getDb();
    final original = labName;
    if (!RegExp(r'^[a-f0-9]{32}$').hasMatch(original) ||
        basename(conn.path) != 'net01-$original.db') {
      throw StateError('lab path');
    }
    final before = await labStats();
    final name = 'upgrade-$old-$original';
    final target = File(join(dirname(conn.path),'net01-$name.db'));
    final source = File(conn.path);
    if (await target.exists()) throw StateError('old copy');
    final checkpoint = await conn.rawQuery('PRAGMA wal_checkpoint(TRUNCATE)');
    if (checkpoint.first.values.first != 0) throw StateError('busy checkpoint');
    await close();
    try {
      await source.copy(target.path);
      final copy = await openDatabase(target.path,password: password,singleInstance:false);
      try {
        if ((await copy.getVersion()) != 15) throw StateError('source schema');
        await copy.transaction((txn) async {
          for (final table in ['mailbox_quarantine','deferred_mailbox_envelopes']) {
            await txn.execute('DROP TABLE $table');
          }
          for (final index in ['idx_messages_peer_created','idx_messages_unread','idx_messages_pending']) {
            await txn.execute('DROP INDEX IF EXISTS $index');
          }
          if (old == 11) {
            await txn.execute('DROP TABLE pending_envelopes');
            await txn.execute('ALTER TABLE messages DROP COLUMN is_read');
          } else {
            await txn.execute('ALTER TABLE pending_envelopes DROP COLUMN logical_kind');
          }
          await txn.execute('PRAGMA user_version=$old');
        });
        if ((await copy.getVersion()) != old) throw StateError('fixture version');
      } finally { await copy.close(); }
      labName=name;
      await ensureOpen(() async=>password);
      final result=await labStats();
      if (jsonEncode(before)!=jsonEncode(result)) throw StateError('migration');
      return {'old':old,'before':before,'after':result};
    } finally {
      await close();
      labName=original;
      await ensureOpen(() async=>password);
    }
  }

  Future<Map<String,Object?>> labStats() async {
    final conn=_getDb();
    final result=<String,Object?>{};
    for(final table in ['messages','contacts','groups','group_members','group_events','relay_ha_result_outbox']){
      final rows=await conn.rawQuery('SELECT * FROM $table ORDER BY rowid');
      result[table]=rows.length;
      final canonical=rows.map((r){
        final keys=r.keys.where((k)=>k!='is_read' && k!='delivery_status').toList()..sort();
        return [for(final k in keys)[k,r[k]]];
      }).toList();
      result['${table}_hash']=crypto.sha256.convert(utf8.encode(jsonEncode(canonical))).toString();
    }
    final ddl = await conn.rawQuery(
        "SELECT name FROM sqlite_master WHERE type IN ('index','table') ORDER BY name");
    final names = ddl.map((row) => row['name']).toSet();
    final columns = await conn.rawQuery('PRAGMA table_info(messages)');
    final pending = await conn.rawQuery('PRAGMA table_info(pending_envelopes)');
    result['schema_ok'] = names.containsAll([
      'mailbox_quarantine','deferred_mailbox_envelopes',
      'idx_messages_peer_created','idx_messages_unread','idx_messages_pending',
      'relay_ha_result_outbox',
    ]) && columns.any((r) => r['name']=='is_read') &&
        pending.any((r) => r['name']=='logical_kind');
    result['version']=await conn.getVersion();
    result['quick']=(await conn.rawQuery('PRAGMA quick_check')).single.values.single;
    result['cipher']=(await conn.rawQuery('PRAGMA cipher_version')).single.values.single;
    return result;
  }

  Future<void> labDenyInsert(String table, bool enable) async {
    if(!RegExp(r'^[a-f0-9]{32}$').hasMatch(labName) ||
       !['messages','group_events'].contains(table)) throw ArgumentError('private db');
    final db=_getDb();
    if(enable){
      await db.execute("CREATE TEMP TRIGGER lab_fail AFTER INSERT ON $table BEGIN SELECT RAISE(ABORT, 'lab_write_failure'); END");
    } else {
      await db.execute('DROP TRIGGER temp.lab_fail');
    }
  }

