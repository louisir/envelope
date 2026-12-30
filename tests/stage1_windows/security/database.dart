  // Included only in the fresh sec07 instrumentation package.
  Future<Map<String, Object?>> securityProbe(String action, String password, List<String> marks) async {
    final conn = _getDb();
    Future<Object?> value(String sql) async => (await conn.rawQuery(sql)).first.values.first;
    final count = await value('SELECT count(*) FROM messages');
    if (count != marks.length || marks.isEmpty) throw StateError('scope');
    if (await value("SELECT count(*) FROM sqlite_master WHERE name='d7_transient'") != 0) {
      throw StateError('interrupted changes committed');
    }
    if (action == 'abortWrite') {
      await conn.transaction((tx) async {
        await tx.execute('CREATE TABLE d7_transient (b BLOB)');
        await tx.execute('INSERT INTO d7_transient VALUES(zeroblob(131072))');
        await tx.execute('DELETE FROM messages WHERE rowid=(SELECT rowid FROM messages LIMIT 1)');
        // The controller stops just this test package while the transaction is open.
        await d7Barrier!();
        throw StateError('abort deadline missed');
      });
    }
    if (action == 'capacity') {
      final old = await value('PRAGMA max_page_count') as int;
      final cap = (await value('PRAGMA page_count') as int) + 2;
      if (await value('PRAGMA max_page_count=$cap') != cap) throw StateError('quota');
      var full = false;
      try {
        // One statement: a failed write must leave an intact existing database.
        await conn.execute('CREATE TABLE d7_transient AS SELECT zeroblob(2097152) AS b');
      } on DatabaseException catch (e) {
        final detail=e.toString().toLowerCase();
        full=detail.contains('sqlite_full') || detail.contains('database or disk is full') ||
             detail.contains('sqlitefullexception') || detail.contains('code 13');
        if (!full) rethrow;
      } finally {
        if (await value('PRAGMA max_page_count=$old') != old) throw StateError('restore quota');
      }
      if (!full || await value("SELECT count(*) FROM sqlite_master WHERE name='d7_transient'") != 0 ||
          await value('SELECT count(*) FROM messages') != count) throw StateError('SQLITE_FULL');
      return {'full':true,'cap_pages':cap,'restored':true};
    }
    final version=await value('PRAGMA cipher_version');
    final mode=await value('PRAGMA journal_mode');
    final sync=await value('PRAGMA synchronous');
    if (version is! String || version.isEmpty || mode!='wal' || sync!=2 ||
        await value('PRAGMA quick_check')!='ok') throw StateError('database configuration');
    final src=File(conn.path);
    final data=await src.readAsBytes();
    if (data.length<32 || ascii.decode(data.take(6).toList(),allowInvalid:true)=='SQLite') {
      throw StateError('plain SQLite');
    }
    int scanned=0;
    for(final suffix in ['','-wal','-shm']){
      final file=File(conn.path+suffix);
      if(!await file.exists()) continue;
      final bytes=await file.readAsBytes();
      if(marks.any(latin1.decode(bytes).contains)) throw StateError('marker in store');
      scanned++;
    }
    // Both controls use independent new names. Never give an incorrect
    // password to the live file, even on a read-only connection.
    await conn.rawQuery('PRAGMA wal_checkpoint(TRUNCATE)');
    Future<bool> opens(String tag,String key) async {
      final copy=await src.copy('${src.path}.d7-${DateTime.now().microsecondsSinceEpoch}-$tag');
      Database? reader;
      try {
        reader=await openDatabase(copy.path,password:key,readOnly:true,singleInstance:false);
        final n=(await reader.rawQuery('SELECT count(*) FROM messages')).single.values.first;
        if(n!=count) throw StateError('copy differs');
        return true;
      } on DatabaseException catch(e) {
        final detail=e.toString().toLowerCase();
        if(tag!='wrong'||!(detail.contains('open_failed')||detail.contains('not a database')||detail.contains('encrypted')||
          detail.contains('sqlite_notadb')||detail.contains('code 26'))) rethrow;
        return false;
      } finally {
        await reader?.close();
        if(await copy.exists()) await copy.delete();
      }
    }
    if(!await opens('right',password) || await opens('wrong',base64Url.encode(List.generate(32,(_)=>Random.secure().nextInt(256))))) {
      throw StateError('database key isolation');
    }
    if(!await opens('confirm',password)) throw StateError('confirmation');
    return {'cipher':version,'wal':true,'synchronous':sync,'right_key':true,
      'wrong_key_rejected':true,'quick_check':true,'scanned':scanned,'marker_hits':0};
  }
  static Future<void> Function()? d7Barrier;
