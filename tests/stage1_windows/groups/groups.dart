part of 'main.dart';

// Only injected into the isolated instrumentation package.
extension _GroupProbe on _Net01 {
  Future<void> groups() async {
    final me=page._requireAndroidIdentity().keyId;
    final contacts=<String,AndroidContactRecord>{};
    for(final raw in cfg['contacts']){
      final c=page._nativeCore.parseContact(raw['contact']);
      final r=AndroidContactRecord(keyId:c.keyId,displayName:c.displayName,
        contactJson:c.contactJson,deviceId:raw['DeviceId']);
      contacts[c.keyId]=r;
      await db.upsertContact(r);
    }
    _Net01.need(contacts.length==3&&!contacts.containsKey(me),'members');
    await page._refreshAndroidChatStore();
    _Net01.emit({'ready':me});
    for(int i=0;i<480;i++){
      final line=await command(i);
      if(line=='stop')return;
      final q=jsonDecode(line) as Map<String,dynamic>;
      final op=q['op'] as String;
      step=op;
      final id=q['id'] as String? ?? '';
      final targets=[for(final k in q['to']??[]) contacts[k]!];
      final group=await db.getGroup(id);
      Future<AndroidGroupMemberRecord> target() async =>
        (await db.getGroupMembers(groupId:id)).singleWhere((m)=>m.keyId==targets.single.keyId);
      final response=<String,dynamic>{'seq':i};
      try {
        switch(op){
          case 'create':
            final created=await page._createAndroidGroup(name:q['name'],policy:q['policy'],invitees:targets);
            response['id']=created.groupId;
          case 'invite':await page._inviteContactsToAndroidGroup(group:group!,invitees:targets);
          case 'accept':await page._acceptAndroidGroupInvite(group!,openGroupAfterAccept:false);
          case 'decline':await page._declineAndroidGroupInvite(group!);
          case 'leave':await page._leaveAndroidGroup(group!);
          case 'remove':await page._removeAndroidGroupMember(group:group!,target:await target());
          case 'endorse':await page._endorseAndroidConsensusMember(group:group!,member:await target());
          case 'trust':await page._verifyAndroidGroupMember(group:group!,member:await target());
          case 'untrust':await page._verifyAndroidGroupMember(group:group!,member:await target(),trusted:false);
          case 'rename':await page._renameAndroidGroup(group:group!,name:q['name']);
          case 'avatar':await page._updateAndroidGroupAvatar(group:group!,avatarSeed:q['name']);
          case 'text':await page._sendAndroidGroupText(group:group!,text:q['text']);
          case 'file':await page._sendAndroidGroupFile(group:group!,file:const AndroidPickedFile(
            name:'d2.bin',mime:'application/octet-stream',uri:'fixture:d2',sizeBytes:4096));
          case 'pull':
            final r=await page._pullAndroidServerMailbox(automatic:true);
            for(final key in ['pulled','imported','acked','duplicates','quarantined','deferred_remaining','skipped']){
              if(r.containsKey(key))response[key]=r[key];
            }
          case 'poll':await page._reconcileAndroidRelayOutbox();
          case 'state':break;
          default:throw StateError('unsupported group probe');
        }
      } on SecureStoreException catch(e){
        response['denied']=e.toString();
      } on StateError catch(e){
        response['denied']=e.message;
      }
      final g=await db.getGroup(response['id']??id);
      if(g!=null){
        response['group']={'id':g.groupId,'policy':g.policy,'name':g.name,'epoch':g.epoch,
          'owner':g.ownerKeyId,'active':g.isActive,'avatar':g.avatarSeed,
          'members':{for(final m in await db.getGroupMembers(groupId:g.groupId))m.keyId:[m.status,m.trustState]},
          'events':[for(final e in await db.getGroupEvents(groupId:g.groupId))[e.eventId,e.type,e.epoch]],
          'texts':[for(final m in await db.getMessages(conversationId:g.groupId))
            if(m.text.startsWith('D2-'))[m.text,m.direction,m.envelopeId]]};
      }
      if(q['inventory']==true || op=='poll'){
        final rows=await db.netRows('relay_ha_outbox');
        response['sent']={for(final r in rows)r['envelope_id']:[r['recipient_key_id'],r['storage_state'],r['delivery_state']]};
        response['received']=[for(final r in await db.netRows('relay_ha_result_outbox'))r['envelope_id']];
      }
      _Net01.emit({'reply':response});
    }
  }
}
