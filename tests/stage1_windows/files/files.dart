part of 'main.dart';

// D5 instrumentation. Identity, phrase and database keys stay in the private app.
extension _FileProbe on _Net01 {
  String hash5(List<int> bytes) => crypto.sha256.convert(bytes).toString();

  Future<List<Map<String,Object>>> rows5() async {
    final out=<Map<String,Object>>[];
    for (final m in await db.getMessages()) {
      final row=<String,Object>{'id':m.envelopeId,'direction':m.direction,'peer':m.peerKeyId};
      if (m.attachmentUri?.isNotEmpty==true) {
        final f=LabFiles.local(m.attachmentUri!);
        final exported=LabFiles.create('check.bin','application/octet-stream',f.readAsBytesSync());
        try {
          final bytes=LabFiles.local(exported.uri).readAsBytesSync();
          row['hash']=hash5(bytes);
          row['bytes']=bytes.length;
        } finally { LabFiles.remove(exported.uri); }
      }
      out.add(row);
    }
    out.sort((a,b)=>(a['id'] as String).compareTo(b['id'] as String));
    return out;
  }

  Future<void> files(Map<String,dynamic> q,Map<String,dynamic> r,List<AndroidContactRecord> targets) async {
    final op=q['op'];
    final me=page._requireAndroidIdentity();
    r['key']=me.keyId;
    AndroidPickedFile picked(Uint8List bytes) {
      final saved=LabFiles.create('d5.bin','application/octet-stream',bytes);
      return AndroidPickedFile(name:saved.name,mime:saved.mime,uri:saved.uri,sizeBytes:bytes.length);
    }
    if (op=='send5'||op=='seal5') {
      final seed=(q['seed'] as String).codeUnits;
      _Net01.need(seed.length==32,'seed');
      final bytes=Uint8List.fromList(List.generate(8192,(i)=>(i*73+seed[i%32])&255));
      final f=picked(bytes);
      r['source']=hash5(bytes);
      if (op=='send5') {
        final message=await page._saveOutgoingAndroidFile(contact:targets.single,file:f);
        await page._deliverAndroidP2pMessage(message,serverUrl:'https://127.0.0.1:1/');
        r['id']=message.envelopeId;
      } else {
        final result=await page._createAndroidFileSealResultForPickedFile(targets.single,f);
        r['wire']=base64.encode(File(result.path).readAsBytesSync());
        r['id']=result.record.envelopeId;
      }
    } else if (op=='open5') {
      final count=LabFiles.root.listSync().length;
      final bytes=base64.decode(q['wire'] as String);
      final f=picked(bytes);
      final before=await rows5();
      try {
        final result=await page._importAndroidOfflineStreamEnvelopeFile(f);
        r['outcome']=result.duplicate?'duplicate':'accepted';
        r['id']=result.message.envelopeId;
      } catch(e) {
        r['outcome']='rejected';
        r['exception']=e.runtimeType.toString();
      } finally { LabFiles.remove(f.uri); }
      r['fileDelta']=LabFiles.root.listSync().length-count;
      _Net01.need(r['fileDelta']==(r['outcome']=='accepted'?1:0),'unexpected file count');
      if (r['outcome']!='accepted') {
        _Net01.need(jsonEncode(before)==jsonEncode(await rows5()),'refusal changed history');
      }
    } else if (op=='backup5') {
      final before=await rows5();
      final backup=await page._createAndroidLocalBackupFile(identity:me);
      final bytes=LabFiles.local(backup.file.uri).readAsBytesSync();
      final raw=utf8.decode(bytes);
      r['encrypted']=hash5(bytes);
      final wrapper=jsonDecode(raw) as Map<String,dynamic>;
      r['contents']=wrapper['contents'];
      final changed=wrapper['envelope_b64'] as String;
      if (q['marker']!=null) {
        // Check the actual serialized backup before import can discard a field.
        final marker=q['marker'] as String;
        final original=await db.getGroupEvents(groupId:q['groupId'] as String);
        _Net01.need(original.singleWhere((e)=>e.type=='group_message').payloadJson.contains(marker),'missing marker');
        final plain=page._nativeCore.decryptOpaquePayload(identityJson:me.identityJson,
          senderContactJson:page._nativeCore.contactFromIdentityJson(me.identityJson),envelopeBase64:changed);
        final payload=utf8.decode(plain.payloadBytes);
        final stored=jsonDecode(payload)['store'];
        _Net01.need(!payload.contains(marker) && (stored['messages'] as List).isEmpty,'backup retained text');
        r['payloadEvents']=[for(final e in stored['group_events'])e['event_id']];
        r['markerExcluded']=true;
      }
      wrapper['envelope_b64']=changed.replaceRange(100,101,changed[100]=='A'?'B':'A');
      final bad=<String,String>{};
      for(final kind in ['wrong','corrupt']){
        try {
          page._decodeAndroidLocalBackupForRestore(
            recoveryPhrase:kind=='wrong'?page._nativeCore.generateRecoveryPhrase():recovery,
            backupJson:kind=='wrong'?raw:jsonEncode(wrapper));
        } catch(e) {bad[kind]=e.runtimeType.toString();}
      }
      _Net01.need(bad.length==2,'invalid backup accepted');
      r['denials']=bad;
      final value=page._decodeAndroidLocalBackupForRestore(recoveryPhrase:recovery,backupJson:raw);
      _Net01.need(value.recovered.keyId==me.keyId,'identity');
      final original=await db.exportLocalBackupStore(recipientIdentityKeyId:me.keyId);
      Map<String,dynamic> summary(AndroidChatStore store)=> {
        'contacts':store.contacts.map((v)=>v.keyId).toList()..sort(),
        'groups':store.groups.map((v)=>v.groupId).toList()..sort(),
        'events':store.groupEvents.map((v)=>v.eventId).toList()..sort(),
      };
      r['before']=summary(original);
      _Net01.need(jsonEncode(before)==jsonEncode(await rows5()),'backup changed state');
      final isolated=base64Url.encode(List.generate(32,(_)=>Random.secure().nextInt(256)));
      await db.close();
      try {
        AndroidDbStore.labName='${name}restore';
        await db.ensureOpen(() async=>isolated);
        _Net01.need((await db.getMessages()).isEmpty && (await db.getChatDirectory()).contacts.isEmpty,'restore not empty');
        final current=await db.getCounterLaneState();
        final fresh=androidPreparePortableBackupRestore(
          backupStore:value.store,currentCounterState:current,recipientIdentityKeyId:value.recovered.keyId,
          newCounterNamespace:page._newAndroidCounterNamespace(androidCounterNamespacesToExclude([current,value.store])),
          newCounterDeviceId:page._newAndroidCounterDeviceId());
        await db.importLocalBackupStore(fresh,recipientIdentityKeyId:value.recovered.keyId);
        await db.close();
        await db.ensureOpen(() async=>isolated);
        r['after']=summary(await db.exportLocalBackupStore(recipientIdentityKeyId:value.recovered.keyId));
        if(q['marker']!=null) {
          final restored=await db.getGroupEvents(groupId:q['groupId'] as String);
          r['storedEvents']=restored.map((e)=>e.eventId).toList();
        }
        r['recovered']=value.recovered.keyId;
        r['restoredRows']=await rows5();
      } finally {
        await db.close();
        AndroidDbStore.labName=name;
        await db.ensureOpen(() async=>databasePassword);
      }
    } else if(op!='rows5') {
      throw StateError('unsupported file probe');
    }
    r['rows']=await rows5();
  }
}
