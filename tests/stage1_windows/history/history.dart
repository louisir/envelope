part of 'main.dart';

extension _HistoryProbe on _Net01 {
  Future<String> historyWords(Map<String,dynamic> q) async {
    final old=q['prior'] as String?;
    if(old==null)return recovery;
    _Net01.need(RegExp(r'^[0-9a-f]{32}$').hasMatch(old),'lab store');
    final raw=File('${folder.parent.path}/$old.vault').readAsBytesSync();
    final data=await _Net01.channel.invokeMethod<Uint8List>('open',raw);
    return jsonDecode(utf8.decode(data!))['words'];
  }

  Future<void> history(Map<String,dynamic> q,Map<String,dynamic> r) async {
    final action=q['op'];
    String hash(List<int> bytes)=>crypto.sha256.convert(bytes).toString();
    Future<List<Map<String,Object?>>> inventory() async {
      final rows=await db.getMessages();
      return [for(final m in rows) {
        'id':m.envelopeId,'peer':m.peerKeyId,'conversation':m.conversationId,'direction':m.direction,'read':m.isRead,'text':m.text,
        if(m.attachmentUri!=null)'hash':hash(LabFiles.local(m.attachmentUri!).readAsBytesSync()),
        if(m.attachmentUri!=null)'size':LabFiles.local(m.attachmentUri!).lengthSync()
      }];
    }
    AndroidPickedFile picked(Uint8List data){
      final f=LabFiles.create('历史 sample.bin','application/octet-stream',data);
      return AndroidPickedFile(name:f.name,mime:f.mime,uri:f.uri,sizeBytes:data.length);
    }
    if(action=='group'){
      final kind=q['kind'] as String;
      final id=q['gid'] as String? ?? '';
      final value=q['value'] as String? ?? '';
      final users=(q['users'] as List? ?? []).cast<String>();
      final g=await db.getGroup(id);
      AndroidPickedFile sample()=>picked(Uint8List.fromList(List.generate(8192,(i)=>(i*73+value.codeUnitAt(i%32))&255)));
      try {
        switch(kind){
          case 'create':
            final created=await page._createAndroidGroup(name:value,policy:q['policy'],invitees:[for(final k in users)(await db.getContact(k))!]);
            r['gid']=created.groupId;
          case 'accept':await page._acceptAndroidGroupInvite(g!,openGroupAfterAccept:false);
          case 'invite':await page._inviteContactsToAndroidGroup(group:g!,invitees:[for(final k in users)(await db.getContact(k))!]);
          case 'text':await page._sendAndroidGroupText(group:g!,text:value);
          case 'file':await page._sendAndroidGroupFile(group:g!,file:sample());
          case 'sealtext':case 'seal':
            final result=await page._sealDeviceGroup(g!,kind=='sealtext'?value:'文件：历史 sample.bin',kind=='seal'?sample():null);
            r['wire']=base64.encode(LabFiles.local(result.record.uri!).readAsBytesSync());
          case 'trust':case 'untrust':case 'endorse':case 'remove':
            final m=(await db.getGroupMember(groupId:id,keyId:value))!;
            if(kind=='remove'){await page._removeAndroidGroupMember(group:g!,target:m);}
            else{await page._verifyAndroidGroupMember(group:g!,member:m,trusted:kind!='untrust');}
          case 'rename':await page._renameAndroidGroup(group:g!,name:value);
          case 'avatar':await page._updateAndroidGroupAvatar(group:g!,avatarSeed:value);
          case 'leave':await page._leaveAndroidGroup(g!);
          default:throw StateError('bad group command');
        }
      }catch(e){
        if(q['reject']!=true)rethrow;
        r['denied']=e.runtimeType.toString();
      }
    }else if(action=='file'||action=='seal'||action=='sealtext'){
      final seed=(q['seed'] as String).codeUnits;
      final data=Uint8List.fromList(List.generate(q['size'],(i)=>(i*73+seed[i%32])&255));
      r['source']=hash(data);
      final contact=(await db.getContact(q['key']))!;
      if(action=='file'){
        await page._sendDeviceFile(picked(data),contact.keyId);
      }else{
        final result=action=='seal'?await page._createAndroidFileSealResultForPickedFile(contact,picked(data)):
          await page._createAndroidTextSealResult(contact,q['seed']);
        r['wire']=base64.encode(LabFiles.local(result.record.uri!).readAsBytesSync());
      }
    }else if(action=='archive'){
      final result=await page._exportDeviceHistory();
      r['wire']=base64.encode(LabFiles.local(result.uri).readAsBytesSync());
    }else if(action=='open'||action=='restore'){
      final input=picked(base64.decode(q['wire']));
      final count=LabFiles.root.listSync().length;
      final before=jsonEncode(await inventory());
      try{
        if(action=='open'){
          await page._openDevicePackage(input);
        }else{
          final phrase=q['wrong']==true?page._nativeCore.generateRecoveryPhrase():await historyWords(q);
          await page._importDeviceHistory(phrase,input);
        }
        r['outcome']='ok';
      }catch(e){
        r['outcome']='rejected';
        r['reason']=e.runtimeType.toString();
        _Net01.need(before==jsonEncode(await inventory())&&LabFiles.root.listSync().length==count,'refusal mutated');
      }finally{LabFiles.remove(input.uri);}
    }else if(action!='rows'){throw StateError('operation');}
    if(q['snapshot']==true){
      r['groups']={for(final g in await db.getGroups())g.groupId:{
        'policy':g.policy,'name':g.name,'owner':g.ownerKeyId,'active':g.isActive,'epoch':g.epoch,'avatar':g.avatarSeed,
        'log':await db.deviceGroupLog(g.groupId),
        'members':{for(final m in await db.getGroupMembers(groupId:g.groupId))m.keyId:m.status},
        'trusted':[for(final m in await db.getGroupMembers(groupId:g.groupId))if(m.trustState=='verified')m.keyId],
      }};
    }
    r['rows']=await inventory();
    r['proofs']=(await db.deviceHistory()).events.length;
  }
}
