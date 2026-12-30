part of 'main.dart';

// Executed only in the private D3 instrumentation APK. Each vault has its
// own random store name. Only public requests and completions leave the app.
extension _SyncProbe on _Net01 {
  static final elapsed=Stopwatch();
  static int imported=0;
  static void committed() {
    if (!elapsed.isRunning) return;
    imported++;
    if (imported%50==0 || imported==120) {
      _Net01.emit({'committed':imported,'elapsed_ms':elapsed.elapsedMilliseconds});
    }
  }
  static late File stateFile;
  static void identity(_EnvelopeHomePageState page, AndroidMultiDeviceState s) {
    page._multiDeviceState = s;
    if (s.isBound) {
      page._secureIdentity = SecureIdentityRecord(identityJson:s.deviceIdentityJson,
        keyId:s.deviceKeyId,displayName:'Sync');
      page._secureIdentityReady = true;
    }
  }
  static Future<void> persist(_EnvelopeHomePageState page, AndroidMultiDeviceState s) async {
    final data = Uint8List.fromList(utf8.encode(s.toJson()));
    final sealed = (await _Net01.channel.invokeMethod<Uint8List>('seal',data))!;
    final tmp = File(stateFile.path+'.tmp');
    await tmp.writeAsBytes(sealed,flush:true);
    await tmp.rename(stateFile.path);
    identity(page,s);
  }
  Future<void> runSync() async {
    stateFile=File('${folder.parent.path}/$name.sync');
    page._secureIdentity=null;
    page._secureIdentityReady=false;
    page._multiDeviceState=null;
    if(await stateFile.exists()) {
      final data=(await _Net01.channel.invokeMethod<Uint8List>('open',await stateFile.readAsBytes()))!;
      identity(page,AndroidMultiDeviceState.fromJson(utf8.decode(data)));
    }
    _Net01.emit({'ready':true,'bound':page._multiDeviceState?.isBound==true});
    for(int i=0;i<550;i++) {
      final line=await command(i);
      if(line=='stop')return;
      final q=jsonDecode(line) as Map<String,dynamic>;
      final action=q['op'] as String;
      step='sync '+action;
      final reply=<String,dynamic>{'seq':i};
      final state=page._multiDeviceState;
      final native=page._nativeCore;
      final key=q['key'] as String?;
      if(action=='root'||action=='request'){
        _Net01.need(state==null,'fresh binding');
        final primary=action=='root';
        final s=AndroidMultiDevice.generate(native:native.multiDevice,displayName:'Android',
          rootIdentityJson:primary?native.recoverIdentity(displayName:'D3 Android',
            recoveryPhrase:native.generateRecoveryPhrase()).identityJson:null);
        await persist(page,s);
        if(primary) {
          await page._multiDeviceClient.initializePrimary();
        } else {
          reply['request']=s.pairingRequest;
        }
      } else if(action=='approve'){
        final request=multiDeviceMap(q['request']);
        reply['approval']=await page._multiDeviceClient.approve(request,
          confirmedChallenge:q['challenge'],contacts:await db.multiDeviceContactSnapshot(
            state!.deviceId,localAccountId:state.accountKeyId),
          snapshotCounter:await page._reserveMultiDeviceCounter());
      } else if(action=='complete'){
        await page._multiDeviceClient.complete(multiDeviceMap(q['approval']),native.parseContact);
        await page._resumeMultiDeviceSnapshot();
      } else if(action=='revoke'){
        if(state==null || !state.isPrimary || state.deviceId==q['device'])throw StateError('authority');
        final cert=(state.roster!['devices'] as List).map(multiDeviceMap).singleWhere((c)=>c['device_id']==q['device']);
        // REVOKE_BODY
      } else if(action=='add'||action=='edit'||action=='delete'){
        if(action=='add'){
          final c=native.parseContact(jsonEncode(q['contact']));
          await db.upsertContact(AndroidContactRecord(keyId:c.keyId,displayName:c.displayName,
            contactJson:c.contactJson,remark:q['remark']),authorDeviceId:state!.deviceId);
        } else if(action=='edit'){
          await db.updateMultiDeviceContactRemark(key!,q['remark'],state!.deviceId);
        } else {
          _Net01.need(await db.deleteMultiDeviceContact(key!,state!.deviceId),'delete');
        }
        await page._syncMultiDeviceContacts();
      } else if(action=='lookup'){
        reply['lookup']=await page._multiDeviceClient.lookup(multiDeviceMap(q['contact']));
      } else if(action=='text'){
        for(final text in q['texts']){
          await page._sendMultiDeviceText(text:text,recipientKeyId:key!);
        }
      } else if(action=='read'){
        reply['changed']=await db.markIncomingMessagesRead(peerKeyId:key!,localAccountId:state!.accountKeyId);
        await page._syncMultiDeviceOutgoing();
      } else if(action=='pull'||action=='blocked'||action=='manual'){
        if(q['measure']==true) {
          imported=0;
          elapsed..reset()..start();
        }
        try {
          reply['sync']=await page._pullMultiDeviceMailbox(automatic:action!='manual');
        } on RelayHaException catch(e){
          if(action!='blocked')rethrow;
          reply['denied']=e.code;
          reply['reason']=e.reasonCode;
        }
      } else if(action=='poll'){
        await page._syncMultiDeviceOutgoing();
      } else {
        _Net01.need(action=='state','command');
      }
      final s=page._multiDeviceState;
      if(s!=null){
        reply['device']=s.deviceId;
        reply['key']=s.deviceKeyId;
        reply['primary']=s.isPrimary;
        reply['bound']=s.isBound;
        if(s.isBound){
          reply['account']=s.accountKeyId;
          reply['version']=s.roster!['roster_version'];
          if(q['detail']==true)reply['roster']=s.roster;
        }
      }
      reply['contacts']={for(final c in await db.getContacts()) c.keyId:c.remark};
      reply['messages']=[for(final m in await db.getMessages())
        [m.text,m.direction.toLowerCase(),m.isRead,m.envelopeId]];
      final rows=await db.netRows('relay_ha_outbox');
      reply['sent']={for(final r in rows)r['envelope_id']:[r['recipient_key_id'],r['storage_state'],r['delivery_state']]};
      reply['received']=[for(final r in await db.netRows('relay_ha_result_outbox'))r['envelope_id']];
      _Net01.emit({'reply':reply});
    }
  }
}
