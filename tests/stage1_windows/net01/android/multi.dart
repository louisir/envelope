part of 'main.dart';

extension _MultiProbe on _Net01 {
  static void need(bool ok, String why) => _Net01.need(ok,why);
  static void emit(Map<String,dynamic> data) => _Net01.emit(data);
  static Future<void> staged(AndroidDbStore db, String logical) async {
    final rows=await db.relayHa.outgoingForLogicalMessage(logical);
    need(rows.length==3,'fanout');
    emit({'frozen':rows.map(AndroidRelayHaAdapter.binding).toList(),'logical':logical});
  }

  Future<Map<String,dynamic>> inspectMulti() async {
    final msg=(await db.getMessages()).single;
    final state=page._multiDeviceState!;
    final receipts=await db.netRows('relay_ha_result_outbox');
    final children=await db.netRows('relay_ha_outbox');
    final peer=(await db.getChatDirectory()).contacts.single;
    need(peer.keyId==msg.peerKeyId,'account');
    return {'count':1,'logical':msg.envelopeId,'direction':msg.direction.toLowerCase(),
      'peer':peer.keyId,'self':state.deviceKeyId,'account':state.accountKeyId,
      'body':_Net01.digest(msg.text),'display':msg.deliveryStatus,
      'acks':[for(final ack in receipts) ack['signed_result_json']],
      'children':[for(final row in children) {
        'binding':AndroidRelayHaAdapter.binding(row),'logical':row['logical_message_id'],
        'storage':row['storage_state'],'delivery':row['delivery_state'],
        'retained':(row['envelope_b64'] as String).isNotEmpty,'result':row['result_evidence_json'],
      }]};
  }

  Future<void> multi(Map<String,dynamic> f,bool fresh) async {
    step='membership';
    final cert=multiDeviceMap(f['certificate']);
    final contact=multiDeviceMap(f['root_contact']);
    final roster=multiDeviceMap(f['roster']);
    final peerRoot=multiDeviceMap(f['peer_contact']);
    final peerRoster=multiDeviceMap(f['peer_roster']);
    final identity=page._requireAndroidIdentity();
    final native=page._nativeCore;
    for(final pair in [(contact,roster),(peerRoot,peerRoster)]){
      native.multiDevice({'op':'verify_roster','now_unix_ms':DateTime.now().millisecondsSinceEpoch,
        'roster':pair.$2,'expected_root_contact':pair.$1,'min_roster_version':1});
    }
    final state=AndroidMultiDeviceState(deviceIdentityJson:identity.identityJson,
      pairingRequest:{'device_contact':cert['device_contact'],'device_id':cert['device_id']},
      certificate:cert,roster:roster,rosters:{contact['key_id'] as String:roster,
        peerRoot['key_id'] as String:peerRoster},publishedVersion:'1',publishedRosterVersion:1);
    need(state.deviceKeyId==identity.keyId && state.deviceId==cfg['label'] &&
      (roster['devices'] as List).any((v)=>multiDeviceCanonical(v)==multiDeviceCanonical(cert)),'member');
    page._multiDeviceState=state;
    final parsed=native.parseContact(jsonEncode(peerRoot));
    final record=AndroidContactRecord(keyId:parsed.keyId,displayName:parsed.displayName,contactJson:parsed.contactJson);
    if(fresh){
      need((await db.getMessages()).isEmpty && (await db.getChatDirectory()).contacts.isEmpty &&
          (await db.netRows('relay_ha_outbox')).isEmpty && (await db.netRows('relay_ha_result_outbox')).isEmpty,'dirty');
      await db.upsertContact(record);
      emit({'empty':true,'key':identity.keyId,'label':state.deviceId});
    }
    page._openAndroidChat(record);
    await page._refreshAndroidChatStore();
    if(op=='check'){
      step='md readback';
      emit({'multi':await inspectMulti()});
      if(cfg['render']==true) await render();
      return;
    }
    if(op=='listen'){
      step='md listen';
      int direct=0;
      String? cached;
      if(cfg['primary']==state.deviceKeyId){
        final status=await page._ensureAndroidP2pListening(syncServerEndpoint:false);
        direct=['direct','ackloss'].contains(flow)?status.port:await reject('direct');
        cached=native.createDeviceEndpointUpdate(identityJson:identity.identityJson,deviceId:state.deviceId,
          p2pTicket:ticket(state.deviceId,self,direct),sessionId:multiDeviceId(),deviceListVersion:1).endpointJson;
        if(flow!='direct'){
          step='md register';
          final route=flow=='route'?status.port:await reject('route');
          final adapter=page._createEnvelopeServerClient() as AndroidRelayHaAdapter;
          try {
            await page._deviceRouter(state,db,adapter,await page._getAndroidRelayClient())
                .register(ticket(state.deviceId,self,route));
          } finally {adapter.close();}
        }
      }
      emit({'listening':direct,'cached':cached});
      final cmd=await command(0);
      if(cmd=='pull'){
        step='md pull';
        final sync=await page._pullMultiDeviceMailbox(automatic:true);
        emit({'pulled':sync});
      } else {need(cmd=='stop','unexpected');}
      emit({'multi':await inspectMulti()});
      return;
    }
    if(op=='send'){
      step='md send';
      need(cfg['text']=='D1-$name','text');
      page._deviceRoutes[cfg['primary']]=multiDeviceMap(jsonDecode(cfg['cached']));
      await page._sendAndroidP2pText(text:cfg['text'],recipientKeyId:parsed.keyId);
    }else{
      step='md resume';
      final original=await inspectMulti();
      need(op=='resume' && original['logical']==cfg['original'],'original');
      emit({'prior':original});
      final row=(await db.relayHa.pendingOutgoing()).singleWhere((r)=>r['recipient_key_id']==cfg['primary']);
      final retry=await db.relayHa.outgoingRetry(row);
      final due=(retry?['next_attempt_at'] as int?)??0;
      final wait=due-DateTime.now().millisecondsSinceEpoch+300;
      need(wait<35000,'delay');
      if(wait>0)await Future<void>.delayed(Duration(milliseconds:wait));
      await page._syncMultiDeviceOutgoing();
    }
    step='md sent';
    emit({'sentState':await inspectMulti()});
    if(await command(0)=='poll'){
      step='md status';
      await page._syncMultiDeviceOutgoing();
      emit({'multi':await inspectMulti()});
    }
  }
}
